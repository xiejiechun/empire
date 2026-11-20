"""Shared exclusive temporary announcement PDF download, parse and cleanup."""
from pathlib import Path
from uuid import uuid4

from empire.contracts.download import FilePolicy
from empire.plugins.collection.unit_prefetch import BorrowedReservation
from empire.plugins.collectors.support import record_error_safely, wait_for_capacity
from empire.sources.fund_announcements import notice_url
from empire.sources.pdf_text import MAX_FILE, RESULT_RESERVATION, PdfParser


class PdfDownloads:
    async def body(self, code, notice, reservation):
        await wait_for_capacity(self.ingest, self.stats)
        if not hasattr(self, "pdf_parser"):
            self.pdf_parser = PdfParser()
        result_lease = None
        if reservation is not None:
            if not reservation.retain_bytes(RESULT_RESERVATION):
                raise ValueError("ETF PDF文本无法容纳于单元共享预算")
        else:
            result_lease = self.http.buffer_budget.try_reserve(RESULT_RESERVATION)
            if result_lease is None:
                raise ValueError("ETF PDF文本共享预算不足")
        response, owned, identity = None, None, None
        try:
            policy = FilePolicy(max_body_bytes=MAX_FILE, max_wire_bytes=MAX_FILE,
                                filename="etf-notice-" + uuid4().hex + ".pdf", signature=b"%PDF-")
            file_reservation = BorrowedReservation(reservation, policy.reservation_bytes) if reservation is not None else None
            response = await self.http.request(
                "GET", notice_url(code, notice["notice_id"]), params={},
                headers={"User-Agent": "Mozilla/5.0", "Referer": self.referer},
                allowed_domains=self.domains, project_id=self.project_id,
                policy=policy, max_retries=self.request_retries, reservation=file_reservation,
            )
            owned = Path(response.artifact["path"])
            stat = owned.lstat()
            identity = stat.st_dev, stat.st_ino
            self.stats["requests"] = self.stats.get("requests", 0) + 1
            self.stats["response_bytes"] = self.stats.get("response_bytes", 0) + response.artifact["bytes"]
            self.stats["wire_bytes"] = self.stats.get("wire_bytes", 0) + response.extensions.get("download", {}).get("wire_bytes", 0)
            try:
                parsed = await self.pdf_parser.parse(owned, response.artifact["sha256"])
            except ValueError as exc:
                failure = ValueError(f"{code} 公告{notice['notice_id']}：{exc}")
                failure.diagnostic_recorded = await record_error_safely(
                    self.records, self.stats, self.project_id, failure,
                    stage="pdf_parse", unavailable_message="ETF PDF错误记录暂不可用",
                    fields=dict(
                        request_url=notice_url(code, notice["notice_id"]),
                        metadata=dict(code=code, notice_id=notice["notice_id"],
                                      file_bytes=response.artifact["bytes"],
                                      file_sha256=response.artifact["sha256"],
                                      parser=getattr(exc, 'pdf_diagnostics', {})),
                    ),
                )
                raise failure from exc
            # The complete original is addressed by the validated announcement ID.
            # Index publication dates remain source dates, without inferred dates.
            return parsed["text"]
        finally:
            try:
                if response is not None:
                    response.close()
                if owned is not None:
                    stat = owned.lstat()
                    if owned.is_symlink() or (stat.st_dev, stat.st_ino) != identity:
                        raise ValueError("ETF PDF临时文件身份变化，拒绝清理")
                    owned.unlink()
            finally:
                if result_lease is not None:
                    result_lease.release()

