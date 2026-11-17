"""Bounded source units on shared HTTP, proxy, backpressure and prefetch resources."""

import hashlib
from datetime import UTC, date, datetime, timedelta

from empire.features.etf_fundamentals import adjustment_source as source
from empire.features.etf_fundamentals.adjustment_contract import validate
from empire.features.etf_fundamentals.contract import digest
from empire.features.etf_fundamentals.download import Downloads


class AdjustmentDownloads(Downloads):
    async def index(self, code, first, category, reservation):
        total, rows = await self.read(
            source.ANNOUNCEMENTS,
            dict(fundcode=code[:6], pageIndex=1, pageSize=100, type=category),
            lambda raw: source.announcements(raw, code, 1, category),
            reservation,
        )
        seen = {r["notice_id"] for r in rows}
        for page in range(2, (total + 99) // 100 + 1):
            if rows and rows[-1]["announced_date"] < first:
                break
            count, more = await self.read(
                source.ANNOUNCEMENTS,
                dict(fundcode=code[:6], pageIndex=page, pageSize=100, type=category),
                lambda raw, n=page: source.announcements(raw, code, n, category),
                reservation,
            )
            if (
                count != total
                or any(r["notice_id"] in seen for r in more)
                or rows
                and more
                and rows[-1]["announced_date"] < more[0]["announced_date"]
            ):
                raise ValueError("ETF公告跨页重排或集合变化，拒绝发布")
            rows.extend(more)
            seen.update(r["notice_id"] for r in more)
        return rows

    async def body(self, code, notice, reservation):
        identity = notice["notice_id"]

        async def page(n):
            # Observed HTTP 200 with a valid identity but no text; one later
            # request returned all pages. Retry this protocol condition once,
            # on the same shared frequency/resource path, never skip the page.
            for attempt in range(2):
                try:
                    return await self.read(
                        source.CONTENT,
                        dict(art_code=identity, client_source="web", page_index=n),
                        lambda raw: source.content_page(raw, code, identity),
                        reservation,
                    )
                except source.EmptyContent:
                    if attempt:
                        raise

        pages, title, announced, body = await page(1)
        date_gap = abs(
            (date.fromisoformat(announced) - date.fromisoformat(notice["announced_date"])).days
        )
        if title != notice["title"] or date_gap > 1:
            raise ValueError(
                f"ETF公告索引与正文标题/日期不一致：{code} {identity} 索引={notice['title']} {notice['announced_date']} 正文={title} {announced}"
            )
        # 510380 AN202503191644711814: fund index 03-19, central notice
        # 03-20. Same immutable article ID, security and exact title; retain the
        # later date as the conservative availability/valuation boundary.
        notice["announced_date"] = max(announced, notice["announced_date"])
        parts, seen, retained = (
            [body],
            {hashlib.sha256(body.encode()).hexdigest()},
            len(body.encode()),
        )
        for n in range(2, pages + 1):
            count, t, d, part = await page(n)
            hashed = hashlib.sha256(part.encode()).hexdigest()
            retained += len(part.encode())
            if (
                (count, t, d) != (pages, title, announced)
                or hashed in seen
                or retained > 2 * 1024 * 1024
            ):
                raise ValueError("ETF公告正文缺页、重复或超过2MiB")
            seen.add(hashed)
            parts.append(part)
        return "\n".join(parts)

    async def basis(self, code, first, last, reservation, cached):
        rows = await self.index(code, "2004-12-30", 1, reservation)
        contracts = [r for r in rows if r["title"].endswith("基金合同")]
        if not any(r["announced_date"] <= last for r in contracts):
            contracts = [r for r in rows if "招募说明书" in r["title"]]
        older = [r for r in contracts if r["announced_date"] < first]
        needed = sorted(
            [r for r in contracts if first <= r["announced_date"] <= last] + older[:1],
            key=lambda r: r["announced_date"],
        )
        if len({r["announced_date"] for r in needed}) != len(needed):
            raise ValueError("ETF同日多份计价文件，须核实版本关系")
        if len(needed) > 32:
            raise ValueError("ETF计价规则年度超过32个版本")
        result = []
        for notice in needed:
            found = cached.get(notice["notice_id"])
            if found:
                value = dict(found)
            else:
                body = await self.body(code, notice, reservation)
                value = source.valuation(body, code, notice)
            if value:
                following = min(
                    (n for n in contracts if n["announced_date"] > notice["announced_date"]),
                    key=lambda n: n["announced_date"],
                    default=None,
                )
                value["valid_to"] = (
                    (
                        date.fromisoformat(following["announced_date"]) - timedelta(days=1)
                    ).isoformat()
                    if following
                    else None
                )
                result.append(value)
        return sorted(result, key=lambda x: x["valid_from"])

    async def fetch_unit(self, unit, *, reservation):
        observed = datetime.now(UTC)
        code, first, last = unit["code"], unit["start"], unit["through"]
        discovered = await self.read(
            f"https://fundf10.eastmoney.com/fhsp_{code[:6]}.html",
            {},
            lambda raw: source.discovery(raw, code),
            reservation,
        )
        notices = await self.index(code, first, 0, reservation)
        related = [r for r in notices if source.EVENT_WORDS.search(r["title"])]
        cached = await self.query.documents(code, int(first[:4]))
        events, matched = [], set()
        for found in discovered:
            stamp = found["effective_date"]
            if not first <= stamp <= last:
                continue
            if found["event_type"] == "cash_dividend":
                events.append(
                    dict(
                        event_key=found["event_key"],
                        effective_date=stamp,
                        record_date=None,
                        event_type="cash_dividend",
                        status="implemented",
                        ratio_new=None,
                        ratio_old=None,
                        pre_shares=None,
                        post_shares=None,
                        rounding_rule="exact",
                        snapshot_basis="confirmed",
                        sequence=0,
                        notice_id=None,
                        announced_date=None,
                        evidence_url=f"https://fundf10.eastmoney.com/fhsp_{code[:6]}.html",
                        evidence_excerpt="来源表明确为每10份派现金，现金分红不调整总份额。",
                        document_hash=digest(found),
                    )
                )
                continue
            near = [
                n
                for n in related
                if 0
                <= (date.fromisoformat(n["announced_date"]) - date.fromisoformat(stamp)).days
                <= 15
                and "结果" in n["title"]
            ]
            parsed = []
            for notice in near:
                item = cached["events"].get(notice["notice_id"])
                if not source.discovery_matches(item, found):
                    body = await self.body(code, notice, reservation)
                    item = source.implemented(body, code, notice, found)
                if item["status"] == "implemented":
                    parsed.append(item)
            if len(parsed) > 1:
                raise ValueError("ETF同一折算有多个实施结果，须核实修订关系")
            if parsed:
                events.append(parsed[0])
                matched.add(parsed[0]["notice_id"])
                result_notice = {
                    **next(n for n in near if n["notice_id"] == parsed[0]["notice_id"]),
                    "effective_date": stamp,
                }
                for n in related:
                    if n["notice_id"] in matched:
                        continue
                    if abs(
                        (date.fromisoformat(n["announced_date"]) - date.fromisoformat(stamp)).days
                    ) <= 30 and source.same_conversion(
                        await self.body(code, n, reservation), n, result_notice
                    ):
                        matched.add(n["notice_id"])
            else:
                placeholder = dict(notice_id=None, announced_date=None, title="尚无可验证实施结果")
                item = source.implemented("", code, placeholder, found)
                item.update(
                    evidence_url=f"https://fundf10.eastmoney.com/fhsp_{code[:6]}.html",
                    evidence_excerpt="来源发现折算，但实际参数、舍入或快照日期尚未确认。",
                )
                events.append(item)
        # Unmapped share-changing notices invalidate this security's range;
        # a missing discovery row never silently becomes ratio 1.
        unresolved = [
            n
            for n in related
            if first <= n["announced_date"] <= last and n["notice_id"] not in matched
        ]
        basis = await self.basis(code, first, last, reservation, cached["basis"])
        payload = dict(
            page=1,
            code=code,
            start=first,
            through=last,
            basis=basis,
            events=sorted(events, key=lambda x: (x["effective_date"], x["event_key"])),
            index_hash=digest(dict(discovered=discovered, notices=notices)),
            index_count=len(notices),
            unresolved_count=len(unresolved),
        )
        return validate(payload), observed
