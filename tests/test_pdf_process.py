"""Independent child bootstrap, strict clocks and cleanup survive parent stalls."""
import asyncio
import ctypes
import hashlib
import os
import subprocess
import threading
import time
from unittest.mock import Mock

import pytest

from empire.sources import pdf_text as module
from tests.etf_pdf_fixture import pdf_bytes


def hold_parent(loop, hold_gil):
    entered = threading.Event()
    if hold_gil:
        sleep = ctypes.PyDLL('kernel32.dll').Sleep
        sleep.argtypes, sleep.restype = [ctypes.c_uint32], None

    def block():
        entered.set()
        sleep(2000) if hold_gil else time.sleep(2)

    loop.call_soon_threadsafe(block)
    assert entered.wait(3)


@pytest.mark.parametrize('phase', ['before-launch', 'after-launch'])
@pytest.mark.parametrize('hold_gil', [False, pytest.param(True,
    marks=pytest.mark.skipif(os.name != 'nt', reason='Windows native GIL stall'))])
async def test_fast_pdf_survives_parent_bootstrap_stall(tmp_path, monkeypatch, phase, hold_gil):
    raw = pdf_bytes('人民币基金完整正文')
    path = tmp_path / 'fast.pdf'
    path.write_bytes(raw)
    loop, original = asyncio.get_running_loop(), subprocess.Popen

    def launch(*args, **kwargs):
        if phase == 'before-launch':
            hold_parent(loop, hold_gil)
        process = original(*args, **kwargs)
        if phase == 'after-launch':
            hold_parent(loop, hold_gil)
        return process

    monkeypatch.setattr(module.subprocess, 'Popen', launch)
    monkeypatch.setattr(module, 'WALL_SECONDS', 1)
    result = await module.PdfParser().parse(path, hashlib.sha256(raw).hexdigest())
    assert result['pages'] == 1 and result['text'] == '人民币基金完整正文'


@pytest.mark.skipif(os.name != 'nt', reason='Windows native GIL stall')
async def test_actual_late_completion_rejected_after_parent_stall(tmp_path, monkeypatch):
    raw = pdf_bytes('不可接受的迟完成')
    path = tmp_path / 'late.pdf'
    path.write_bytes(raw)
    original_command, original = module.worker_command, subprocess.Popen
    loop = asyncio.get_running_loop()

    def command(*args):
        cmd, env = original_command(*args)
        cmd[2] = cmd[2].replace('from empire.sources', 'time.sleep(1.15); from empire.sources')
        return cmd, env

    def launch(*args, **kwargs):
        process = original(*args, **kwargs)
        hold_parent(loop, True)
        return process

    monkeypatch.setattr(module, 'worker_command', command)
    monkeypatch.setattr(module.subprocess, 'Popen', launch)
    monkeypatch.setattr(module, 'WALL_SECONDS', 1)
    with pytest.raises(ValueError, match='墙钟时限') as error:
        await module.PdfParser().parse(path, hashlib.sha256(raw).hexdigest())
    assert error.value.pdf_diagnostics['phase'] == 'late_result'


def test_venv_launch_owns_actual_interpreter_without_bootstrap_pipe():
    command, env = module.worker_command('space in notice.pdf', 'a'*64, 'own-memory')
    assert command[-3:] == ['space in notice.pdf', 'a'*64, 'own-memory']
    assert command[1] == '-c' and 'parse_worker' in command[2]
    if os.name == 'nt' and module.sys.prefix != module.sys.base_prefix:
        assert command[0] == module.sys._base_executable
        assert env['__PYVENV_LAUNCHER__'] == module.sys.executable


class Process:
    def __init__(self, args, **kwargs):
        self.args, self.pid, self.returncode = args, 123, None
        self.killed, self.reaped = threading.Event(), False

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -1
        self.killed.set()

    def wait(self, timeout=None):
        if self.returncode is None:
            if timeout is not None:
                raise subprocess.TimeoutExpired(self.args, timeout)
            assert self.killed.wait(3)
        self.reaped = True
        return self.returncode


def assert_memory_released(name):
    with pytest.raises(FileNotFoundError):
        module.shared_memory.SharedMemory(name=name)


@pytest.mark.parametrize('phase', ['startup', 'waiting'])
async def test_repeated_cancel_reaps_child_before_slot_release(monkeypatch, phase):
    started, release, children = threading.Event(), threading.Event(), []

    class Blocking(Process):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            children.append(self)
            if phase == 'startup':
                started.set()
                assert release.wait(3)

        def wait(self, timeout=None):
            started.set()
            assert self.killed.wait(3)
            return super().wait(timeout)

    monkeypatch.setattr(module.subprocess, 'Popen', Blocking)
    parser = module.PdfParser()
    task = asyncio.create_task(parser.parse('owned.pdf', 'a'*64))
    assert await asyncio.to_thread(started.wait, 3)
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    p = children[0]
    assert p.killed.is_set() and p.reaped and parser.slots._value == 2
    assert_memory_released(p.args[-1])


async def test_timeout_not_retried_and_reaps_child_and_memory(monkeypatch):
    children = []

    def factory(*args, **kwargs):
        p = Process(*args, **kwargs)
        children.append(p)
        return p

    launch = Mock(side_effect=factory)
    monkeypatch.setattr(module.subprocess, 'Popen', launch)
    with pytest.raises(ValueError, match='墙钟时限') as error:
        await module.PdfParser().parse('owned.pdf', 'a'*64)
    assert error.value.pdf_diagnostics['phase'] == 'startup'
    p = children[0]
    assert p.killed.is_set() and p.reaped
    launch.assert_called_once()
    assert launch.call_args.kwargs['stdin'] == subprocess.DEVNULL
    assert launch.call_args.kwargs['stdout'] == subprocess.DEVNULL
    assert_memory_released(p.args[-1])


async def test_actual_hung_interpreter_terminated_and_reaped(monkeypatch):
    command, env = module.worker_command('owned.pdf', 'a'*64, 'unused')
    command[2] = 'import time; time.sleep(30)'
    children, original = [], subprocess.Popen

    def launch(*args, **kwargs):
        p = original(*args, **kwargs)
        children.append(p)
        return p

    monkeypatch.setattr(module, 'worker_command', lambda *args: (command, env))
    monkeypatch.setattr(module.subprocess, 'Popen', launch)
    monkeypatch.setattr(module, 'WALL_SECONDS', 0.15)
    before = time.monotonic()
    parser = module.PdfParser()
    with pytest.raises(ValueError, match='墙钟时限'):
        await parser.parse('owned.pdf', 'a'*64)
    assert 0.1 <= time.monotonic()-before < 5
    assert len(children) == 1 and children[0].returncode not in (None, 0)
    assert parser.slots._value == 2


async def test_two_shared_slots_and_waiting_cancel_does_not_launch(monkeypatch):
    release, started = threading.Event(), 0

    def run(self, *args):
        nonlocal started
        started += 1
        assert release.wait(3)
        return {'text': 'ok', 'pages': 1}

    monkeypatch.setattr(module.OwnedPdfProcess, 'run', run)
    first, second = module.PdfParser(), module.PdfParser()
    assert first.slots is second.slots
    tasks = [asyncio.create_task(p.parse('owned.pdf', 'a'*64)) for p in (first, second, first)]
    try:
        async with asyncio.timeout(2):
            while started < 2:
                await asyncio.sleep(0.01)
        tasks[-1].cancel()
        with pytest.raises(asyncio.CancelledError):
            await tasks[-1]
        assert started == 2
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert first.slots._value == 2


@pytest.mark.parametrize('kind', ['non-object', 'invalid-json', 'oversize', 'unpublished',
    'bad-magic', 'late', 'backward-clock', 'future-clock', 'crashed'])
async def test_invalid_or_late_results_fail_and_release_memory(monkeypatch, kind):
    children = []

    class Invalid(Process):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            memory = module.shared_memory.SharedMemory(name=self.args[-1])
            try:
                output = b'[]' if kind == 'non-object' else b'bad-json' if kind == 'invalid-json' else b'{"text":"ok","pages":1}'
                memory.buf[module.RESULT_HEADER.size:module.RESULT_HEADER.size+len(output)] = output
                if kind != 'unpublished':
                    started = finished = time.monotonic_ns()
                    if kind == 'late':
                        started -= int((module.WALL_SECONDS+1)*1e9)
                    if kind == 'backward-clock':
                        finished = 1
                    if kind == 'future-clock':
                        finished += int(600e9)
                    module.RESULT_HEADER.pack_into(memory.buf, 0,
                        b'broken!!' if kind == 'bad-magic' else module.RESULT_MAGIC,
                        module.RESULT_BYTES+1 if kind == 'oversize' else len(output), started, finished)
            finally:
                memory.close()
            self.returncode = 1 if kind == 'crashed' else 0
            children.append(self)

    monkeypatch.setattr(module.subprocess, 'Popen', Invalid)
    parser = module.PdfParser()
    with pytest.raises(ValueError):
        await parser.parse('owned.pdf', 'a'*64)
    p = children[0]
    assert p.reaped and parser.slots._value == 2
    assert_memory_released(p.args[-1])


async def test_creation_failure_releases_result_mapping(monkeypatch):
    original, names = module.shared_memory.SharedMemory, []

    def memory(**kwargs):
        result = original(**kwargs)
        names.append(result.name)
        return result

    def fail(*args, **kwargs):
        raise OSError('process creation failed')

    monkeypatch.setattr(module.shared_memory, 'SharedMemory', memory)
    monkeypatch.setattr(module.subprocess, 'Popen', fail)
    with pytest.raises(OSError, match='process creation failed'):
        await module.PdfParser().parse('owned.pdf', 'a'*64)
    assert len(names) == 1
    assert_memory_released(names[0])


async def test_crashed_worker_records_phase_exit_code_and_limits(monkeypatch):
    class Crashed(Process):
        def wait(self, timeout=None):
            self.returncode = 23
            return self.returncode

    monkeypatch.setattr(module.subprocess, 'Popen', Crashed)
    with pytest.raises(ValueError, match='退出码 23') as error:
        await module.PdfParser().parse('owned.pdf', 'a'*64)
    diagnostics = error.value.pdf_diagnostics
    assert diagnostics['phase'] == 'startup' and diagnostics['exit_code'] == 23
    assert diagnostics['cpu_limit_seconds'] == 20 and diagnostics['memory_limit_bytes'] == 256 * 1024**2
