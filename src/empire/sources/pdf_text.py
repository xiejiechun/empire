"""Single strict, bounded PDF parser for source announcements."""

import asyncio
import codecs
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO
from multiprocessing import shared_memory
from pathlib import Path
from weakref import WeakKeyDictionary

from empire.plugins.infra.sql_lane import settle

MAX_FILE, MAX_TEXT, MAX_PAGES = 32 * 1024**2, 2 * 1024**2, 256
MEMORY_LIMIT, CPU_SECONDS, WALL_SECONDS = 256 * 1024**2, 20, 60
RESULT_BYTES = 3 * MAX_TEXT
RESULT_HEADER = struct.Struct('<8sQQQ')
RESULT_RESERVATION = 2 * RESULT_BYTES + MAX_TEXT + RESULT_HEADER.size
RESULT_MAGIC = b'EMPPDF1!'


def limit_worker():
    """Apply limits before importing the PDF engine; keep the Windows job alive."""
    if os.name != "nt":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))
        resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
        return None
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [
            ("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
            ("flags", wintypes.DWORD), ("min_working", ctypes.c_size_t),
            ("max_working", ctypes.c_size_t), ("active_processes", wintypes.DWORD),
            ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
            ("scheduling", wintypes.DWORD),
        ]

    class Counters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in
                    ("read_ops", "write_ops", "other_ops", "read_bytes", "write_bytes", "other_bytes")]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", Counters),
                    ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                    ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    job = kernel.CreateJobObjectW(None, None)
    limits = Extended()
    limits.basic.flags = 0x100 | 0x2000 | 0x2  # process memory, kill on close, CPU time
    limits.basic.process_time = CPU_SECONDS * 10_000_000
    limits.process_memory = MEMORY_LIMIT
    if not job or not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        raise RuntimeError("ETF PDF解析内存限制设置失败")
    if not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
        raise RuntimeError("ETF PDF解析进程隔离失败")
    return job


def extract(path, expected_hash):
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    target = Path(path)
    if not 1 <= target.stat().st_size <= MAX_FILE:
        raise ValueError("ETF PDF文件大小超限")
    with target.open("rb") as stream:
        raw = stream.read(MAX_FILE + 1)
    if len(raw) > MAX_FILE or hashlib.sha256(raw).hexdigest() != expected_hash:
        raise ValueError("ETF PDF文件摘要变化或大小超限")
    corrected = False
    try:
        reader = PdfReader(BytesIO(raw), strict=True)
    except PdfReadError as exc:
        # Some source PDFs point at the CRLF immediately before xref. Only
        # correct that exact bounded padding; retain strict parsing throughout.
        footer = re.search(rb"startxref\s+([0-9]+)\s+%%EOF\s*$", raw[-1024:])
        if str(exc) != "Broken xref table" or footer is None:
            raise
        offset = int(footer[1])
        padding = re.match(rb"([\x00\t\n\f\r ]{1,16})xref(?=[\x00\t\n\f\r ])", raw[offset:offset + 21])
        if padding is None:
            raise
        start = len(raw) - min(len(raw), 1024) + footer.start(1)
        end = start + len(footer[1])
        repaired = raw[:start] + str(offset + len(padding[1])).encode() + raw[end:]
        reader = PdfReader(BytesIO(repaired), strict=True)
        corrected = True
    if reader.is_encrypted:
        raise ValueError("ETF PDF加密或页数超限")
    root = reader.trailer.get("/Root")
    root = root.get_object() if root is not None else None
    if root is None or root.get("/Type") != "/Catalog" or "/Pages" not in root:
        raise ValueError("ETF PDF完整目录缺失")
    page_count, count_mismatch = complete_pages(root["/Pages"])
    if len(reader.pages) != page_count:
        raise ValueError("ETF PDF页树与解析页集合不一致")
    parts, count = [], 0
    for page in reader.pages:
        text = page.extract_text()
        # PDF CMaps may expose UTF-16 surrogates. Join valid pairs and keep
        # an explicit replacement for unmapped code units, never drop them.
        text = text.encode("utf-16-le", errors="surrogatepass").decode("utf-16-le", errors="replace")
        count += len(text.encode("utf-8")) + int(bool(parts))
        if count > MAX_TEXT or len(text) > 32768:
            raise ValueError("ETF PDF文本大小超限")
        parts.append(text)
    text = "\n".join(parts)
    if not text.strip():
        raise ValueError("ETF PDF没有可验证文本，未启用OCR")
    return dict(text=text, pages=len(parts), xref_padding_corrected=corrected,
                page_count_mismatch=count_mismatch)


def complete_pages(root):
    """Enumerate every explicit Kids reference; Count is not a traversal bound.

    Source PDFs can append a complete subtree without refreshing ancestor
    Count values. Missing references, duplicate leaves and cycles still fail.
    """
    from pypdf.errors import PdfReadError
    from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NumberObject

    seen, leaves, mismatches = set(), 0, 0

    def walk(ref, depth):
        nonlocal leaves, mismatches
        if depth > 64 or not isinstance(ref, IndirectObject):
            raise ValueError("ETF PDF页树引用或层级无效")
        identity = ref.idnum, ref.generation
        if identity in seen or len(seen) >= 1024:
            raise ValueError("ETF PDF页树重复、循环或节点超限")
        seen.add(identity)
        try:
            node = ref.get_object()
        except PdfReadError as exc:
            raise ValueError("ETF PDF页树对象缺失") from exc
        if not isinstance(node, DictionaryObject):
            raise ValueError("ETF PDF页树对象缺失")
        if node.get("/Type") == "/Page":
            if "/Kids" in node:
                raise ValueError("ETF PDF叶页包含子树")
            leaves += 1
            if leaves > MAX_PAGES:
                raise ValueError("ETF PDF页数超限")
            return 1
        children, declared = node.get("/Kids"), node.get("/Count")
        if (node.get("/Type") != "/Pages" or not isinstance(children, ArrayObject)
                or not 1 <= len(children) <= MAX_PAGES
                or not isinstance(declared, NumberObject) or not 0 <= declared <= MAX_PAGES):
            raise ValueError("ETF PDF完整页树缺失或超限")
        actual = sum(walk(child, depth + 1) for child in children)
        mismatches += int(actual != declared)
        return actual

    reference = getattr(root, "indirect_reference", None)
    return walk(reference, 0), mismatches


def encoded_result(result):
    output = json.dumps(result, ensure_ascii=False).encode("utf-8")
    if len(output) > 3 * MAX_TEXT:
        return b'{"error":"ETF PDF encoded text exceeds shared result budget"}'
    return output


def parse_worker(path, expected_hash, result_name, *, started):
    """One isolated parser publishes its complete result and completion clock."""
    with open(os.devnull, 'w', encoding='utf8') as quiet, redirect_stdout(quiet), redirect_stderr(quiet):
        _job_handle = limit_worker()
        result_memory = shared_memory.SharedMemory(name=result_name)
        if os.name != 'nt':
            # An independently launched POSIX interpreter has its own tracker;
            # only the creating parent owns unlinking this result mapping.
            from multiprocessing import resource_tracker
            resource_tracker.unregister(result_memory._name, 'shared_memory')
        try:
            RESULT_HEADER.pack_into(result_memory.buf, 0, b'EMPPDF0!', 0, started, 0)
            try:
                result = extract(path, expected_hash)
            except Exception as exc:
                reason = str(exc).encode('utf8', errors='replace').decode('utf8')[:256]
                result = dict(error=type(exc).__name__ + ': ' + reason)
            output = encoded_result(result)
            result_memory.buf[RESULT_HEADER.size:RESULT_HEADER.size + len(output)] = output
            RESULT_HEADER.pack_into(result_memory.buf, 0, RESULT_MAGIC, len(output), started, time.monotonic_ns())
        finally:
            result_memory.close()


def worker_command(path, expected_hash, result_name):
    """No post-launch parent bootstrap pipe; launch the actual venv interpreter."""
    executable, env = sys.executable, os.environ.copy()
    if os.name == 'nt' and sys.prefix != sys.base_prefix:
        executable = sys._base_executable
        env['__PYVENV_LAUNCHER__'] = sys.executable
    code = ('import time; started=time.monotonic_ns(); '
            'from empire.sources.pdf_text import parse_worker; import sys; '
            'parse_worker(*sys.argv[1:], started=started)')
    return [executable, '-c', code, str(path), expected_hash, result_name], env


class OwnedPdfProcess:
    """Own the actual interpreter and memory until OS exit and cleanup."""
    def __init__(self):
        self.lock = threading.Lock()
        self.cancelled = threading.Event()
        self.process = None

    def cancel(self):
        self.cancelled.set()
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                self.process.kill()

    def run(self, path, expected_hash):
        if self.cancelled.is_set():
            return None
        process, result_memory = None, None
        try:
            result_memory = shared_memory.SharedMemory(create=True, size=RESULT_HEADER.size + RESULT_BYTES)
            command, env = worker_command(path, expected_hash, result_memory.name)
            launched = time.monotonic_ns()
            process = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            with self.lock:
                self.process = process
            if self.cancelled.is_set():
                self.cancel()
            try:
                process.wait(timeout=WALL_SECONDS)
            except subprocess.TimeoutExpired as exc:
                magic, _, _, finished = RESULT_HEADER.unpack_from(result_memory.buf)
                failure = ValueError(f'ETF PDF解析超过{WALL_SECONDS}秒墙钟时限，未确认正文')
                failure.pdf_diagnostics = dict(phase='exit' if finished else
                    'parse' if magic == b'EMPPDF0!' else 'startup', wall_seconds=WALL_SECONDS,
                    parent_elapsed_seconds=round((time.monotonic_ns()-launched)/1e9, 3))
                raise failure from exc
            if process.returncode != 0:
                magic, _, _, finished = RESULT_HEADER.unpack_from(result_memory.buf)
                phase = 'exit' if finished else 'parse' if magic == b'EMPPDF0!' else 'startup'
                failure = ValueError(f"ETF PDF解析进程异常退出（{phase}，退出码 {process.returncode}）")
                failure.pdf_diagnostics = dict(phase=phase, exit_code=process.returncode,
                    cpu_limit_seconds=CPU_SECONDS, memory_limit_bytes=MEMORY_LIMIT,
                    parent_elapsed_seconds=round((time.monotonic_ns()-launched)/1e9, 3))
                raise failure
            magic, length, started, finished = RESULT_HEADER.unpack_from(result_memory.buf)
            if (magic != RESULT_MAGIC or not 0 < length <= RESULT_BYTES or started < launched
                    or finished < started or finished > time.monotonic_ns()):
                raise ValueError('ETF PDF共享结果结构或长度无效')
            if finished - started > int(WALL_SECONDS * 1_000_000_000):
                failure = ValueError(f'ETF PDF解析超过{WALL_SECONDS}秒墙钟时限，未确认正文')
                failure.pdf_diagnostics = dict(phase='late_result', wall_seconds=WALL_SECONDS,
                    worker_elapsed_seconds=round((finished-started)/1e9, 3))
                raise failure
            view = result_memory.buf[RESULT_HEADER.size:RESULT_HEADER.size + length]
            try:
                output = codecs.decode(view, 'utf8')
            finally:
                view.release()
            # Release the IPC mapping before building Python result objects.
            result_memory.close()
            result_memory.unlink()
            result_memory = None
            result = json.loads(output)
            if not isinstance(result, dict) or "error" in result:
                raise ValueError("ETF PDF无法解析：" + str(result.get("error", "结果无效") if isinstance(result, dict) else "结果无效"))
            return result
        finally:
            self.cancel()
            if process is not None:
                process.wait()
            with self.lock:
                self.process = None
            if result_memory is not None:
                result_memory.close()
                result_memory.unlink()


_SLOTS = WeakKeyDictionary()


class PdfParser:
    def __init__(self):
        loop = asyncio.get_running_loop()
        self.slots = _SLOTS.setdefault(loop, asyncio.Semaphore(2))

    async def parse(self, path, expected_hash):
        async with self.slots:
            owner = OwnedPdfProcess()
            task = asyncio.create_task(asyncio.to_thread(owner.run, path, expected_hash))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                owner.cancel()
                try:
                    await settle(task)
                except (Exception, asyncio.CancelledError):
                    pass
                raise


