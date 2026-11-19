"""Child completion and ownership survive both event-loop and GIL stalls."""

import asyncio
import ctypes
import hashlib
import os
import threading
import time
from multiprocessing.process import BaseProcess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from empire.sources import pdf_text as module
from tests.etf_pdf_fixture import pdf_bytes


@pytest.mark.parametrize(
    "hold_gil",
    [
        False,
        pytest.param(
            True, marks=pytest.mark.skipif(os.name != "nt", reason="Windows GIL-held native call")
        ),
    ],
)
async def test_fast_pdf_survives_parent_stall_past_deadline(tmp_path, monkeypatch, hold_gil):
    raw = pdf_bytes("人民币基金完整正文")
    path = tmp_path / "fast.pdf"
    path.write_bytes(raw)
    loop = asyncio.get_running_loop()
    original = BaseProcess.start
    if hold_gil:
        sleep = ctypes.PyDLL("kernel32.dll").Sleep
        sleep.argtypes = [ctypes.c_uint32]
        sleep.restype = None

        def block():
            sleep(1500)
    else:

        def block():
            time.sleep(1.5)

    def start(process):
        original(process)
        loop.call_soon_threadsafe(lambda: loop.call_later(0.05, block))

    monkeypatch.setattr(BaseProcess, "start", start)
    monkeypatch.setattr(module, "WALL_SECONDS", 1)
    result = await module.PdfParser().parse(path, hashlib.sha256(raw).hexdigest())
    assert result["pages"] == 1 and result["text"] == "人民币基金完整正文"


def delayed_parse_worker(*args):
    time.sleep(1.15)
    module.parse_worker(*args)


@pytest.mark.skipif(os.name != "nt", reason="Windows GIL-held native call")
async def test_real_late_completion_is_rejected_after_parent_gil_stall(tmp_path, monkeypatch):
    raw = pdf_bytes("不可接受的迟完成")
    path = tmp_path / "late.pdf"
    path.write_bytes(raw)
    context = module.get_context("spawn")
    original = BaseProcess.start
    loop = asyncio.get_running_loop()
    sleep = ctypes.PyDLL("kernel32.dll").Sleep
    sleep.argtypes = [ctypes.c_uint32]
    sleep.restype = None

    def block():
        sleep(1800)

    def start(process):
        original(process)
        loop.call_soon_threadsafe(lambda: loop.call_later(0.05, block))

    def factory(**kwargs):
        kwargs["target"] = delayed_parse_worker
        return context.Process(**kwargs)

    monkeypatch.setattr(BaseProcess, "start", start)
    monkeypatch.setattr(module, "get_context", lambda _: SimpleNamespace(Process=factory))
    monkeypatch.setattr(module, "WALL_SECONDS", 1)
    with pytest.raises(ValueError, match="墙钟时限"):
        await module.PdfParser().parse(path, hashlib.sha256(raw).hexdigest())


class Process:
    def __init__(self, *, args, **kwargs):
        self.args = args
        self.pid = None
        self.sentinel = 123
        self.exitcode = None
        self.closed = False
        self.killed = threading.Event()

    def start(self):
        self.pid = 123

    def is_alive(self):
        return self.pid is not None and self.exitcode is None

    def kill(self):
        self.exitcode = -1
        self.killed.set()

    def join(self):
        assert self.exitcode is not None

    def close(self):
        self.closed = True


def assert_memory_released(name):
    with pytest.raises(FileNotFoundError):
        module.shared_memory.SharedMemory(name=name)


@pytest.mark.parametrize("phase", ["startup", "waiting"])
async def test_repeated_cancel_reaps_child_and_memory_before_slot_release(monkeypatch, phase):
    started, release = threading.Event(), threading.Event()
    children = []

    class Blocking(Process):
        def start(self):
            started.set()
            if phase == "startup":
                assert release.wait(3)
            super().start()

    def factory(**kwargs):
        process = Blocking(**kwargs)
        children.append(process)
        return process

    monkeypatch.setattr(module, "get_context", lambda _: SimpleNamespace(Process=factory))
    monkeypatch.setattr(
        module, "wait_processes", lambda *a, **k: [123] if children[0].killed.wait(3) else []
    )
    parser = module.PdfParser()
    task = asyncio.create_task(parser.parse("owned.pdf", "a" * 64))
    assert await asyncio.to_thread(started.wait, 3)
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    p = children[0]
    assert p.killed.is_set() and p.closed and parser.slots._value == 2
    assert_memory_released(p.args[-1])


async def test_timeout_is_not_retried_and_reaps_owned_child_and_memory(monkeypatch):
    children = []

    def factory(**kwargs):
        p = Process(**kwargs)
        children.append(p)
        return p

    spawn = Mock(side_effect=factory)
    monkeypatch.setattr(module, "get_context", lambda _: SimpleNamespace(Process=spawn))
    monkeypatch.setattr(module, "wait_processes", lambda *a, **k: [])
    with pytest.raises(ValueError, match="墙钟时限"):
        await module.PdfParser().parse("owned.pdf", "a" * 64)
    p = children[0]
    assert p.killed.is_set() and p.closed
    spawn.assert_called_once()
    assert_memory_released(p.args[-1])


async def test_actual_hung_spawn_child_is_terminated_and_reaped(monkeypatch):
    context = module.get_context("spawn")
    original_close = BaseProcess.close
    retired = []

    def close(p):
        retired.append((p.pid, p.exitcode))
        original_close(p)

    def factory(**kwargs):
        return context.Process(target=time.sleep, args=(30,))

    monkeypatch.setattr(BaseProcess, "close", close)
    monkeypatch.setattr(module, "get_context", lambda _: SimpleNamespace(Process=factory))
    monkeypatch.setattr(module, "WALL_SECONDS", 0.15)
    before = time.monotonic()
    parser = module.PdfParser()
    with pytest.raises(ValueError, match="墙钟时限"):
        await parser.parse("owned.pdf", "a" * 64)
    assert 0.1 <= time.monotonic() - before < 5
    assert len(retired) == 1 and retired[0][0] and retired[0][1] not in (None, 0)
    assert parser.slots._value == 2


async def test_consumers_share_two_slots_and_waiting_cancel_does_not_spawn(monkeypatch):
    lock = threading.Lock()
    release = threading.Event()
    active = peak = started = 0

    def run(self, *args):
        nonlocal active, peak, started
        with lock:
            active += 1
            started += 1
            peak = max(peak, active)
        try:
            assert release.wait(3)
            return {"text": "ok", "pages": 1}
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(module.OwnedPdfProcess, "run", run)
    first, second = module.PdfParser(), module.PdfParser()
    assert first.slots is second.slots
    tasks = [asyncio.create_task(p.parse("owned.pdf", "a" * 64)) for p in (first, second, first)]
    try:
        async with asyncio.timeout(2):
            while started < 2:
                await asyncio.sleep(0.01)
        tasks[-1].cancel()
        with pytest.raises(asyncio.CancelledError):
            await tasks[-1]
        assert started == 2 and peak == 2
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert active == 0 and first.slots._value == 2


@pytest.mark.parametrize(
    "kind",
    [
        "non-object",
        "invalid-json",
        "oversize",
        "unpublished",
        "bad-magic",
        "late",
        "backward-clock",
        "crashed",
    ],
)
async def test_invalid_or_late_result_fails_and_releases_memory(monkeypatch, kind):
    children = []

    class Invalid(Process):
        def start(self):
            super().start()
            memory = module.shared_memory.SharedMemory(name=self.args[-1])
            try:
                output = (
                    b"[]"
                    if kind == "non-object"
                    else b"bad-json"
                    if kind == "invalid-json"
                    else b'{"text":"ok","pages":1}'
                )
                memory.buf[module.RESULT_HEADER.size : module.RESULT_HEADER.size + len(output)] = (
                    output
                )
                if kind != "unpublished":
                    finished = time.monotonic_ns()
                    if kind == "late":
                        finished += int((module.WALL_SECONDS + 1) * 1_000_000_000)
                    if kind == "backward-clock":
                        finished = 1
                    module.RESULT_HEADER.pack_into(
                        memory.buf,
                        0,
                        b"broken!!" if kind == "bad-magic" else module.RESULT_MAGIC,
                        module.RESULT_BYTES + 1 if kind == "oversize" else len(output),
                        finished,
                    )
            finally:
                memory.close()
            self.exitcode = 1 if kind == "crashed" else 0

    def factory(**kwargs):
        p = Invalid(**kwargs)
        children.append(p)
        return p

    monkeypatch.setattr(module, "get_context", lambda _: SimpleNamespace(Process=factory))
    monkeypatch.setattr(module, "wait_processes", lambda *a, **k: [123])
    parser = module.PdfParser()
    with pytest.raises(ValueError):
        await parser.parse("owned.pdf", "a" * 64)
    p = children[0]
    assert p.closed and parser.slots._value == 2
    assert_memory_released(p.args[-1])


async def test_constructor_failure_releases_allocated_result_mapping(monkeypatch):
    original = module.shared_memory.SharedMemory
    names = []

    def memory(**kwargs):
        result = original(**kwargs)
        names.append(result.name)
        return result

    def fail(**kwargs):
        raise OSError("process creation failed")

    monkeypatch.setattr(module.shared_memory, "SharedMemory", memory)
    monkeypatch.setattr(module, "get_context", lambda _: SimpleNamespace(Process=fail))
    with pytest.raises(OSError, match="process creation failed"):
        await module.PdfParser().parse("owned.pdf", "a" * 64)
    assert len(names) == 1
    with pytest.raises(FileNotFoundError):
        original(name=names[0])
