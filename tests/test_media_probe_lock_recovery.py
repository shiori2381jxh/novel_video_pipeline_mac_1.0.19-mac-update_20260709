import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app import concurrency
from app.backends import tts
from app import pipeline_runner


def test_empty_new_lock_is_not_removed(monkeypatch, tmp_path):
    monkeypatch.setattr(concurrency, "LOCK_DIR", tmp_path)
    pool = concurrency.SlotPool("probe", "unused", 1, 1)
    monkeypatch.setattr(pool, "limit", lambda: 1)
    lock = tmp_path / "probe_0.lock"
    lock.touch()
    assert pool._try_acquire("other", "other-token") is None
    assert lock.exists()
    old = time.time() - 60
    os.utime(lock, (old, old))
    assert pool._try_acquire("other", "other-token") == lock


def test_releasing_slot_does_not_remove_replacement(monkeypatch, tmp_path):
    monkeypatch.setattr(concurrency, "LOCK_DIR", tmp_path)
    pool = concurrency.SlotPool("probe", "unused", 1, 1)
    monkeypatch.setattr(pool, "limit", lambda: 1)
    lock = tmp_path / "probe_0.lock"
    with pool.acquire(action="test"):
        lock.write_text(f"{os.getpid()}\ntoken=another-owner\n", encoding="utf-8")
    assert lock.exists()


def test_release_retries_windows_sharing_violation(monkeypatch, tmp_path):
    from pathlib import Path

    monkeypatch.setattr(concurrency, "LOCK_DIR", tmp_path)
    pool = concurrency.SlotPool("probe", "unused", 1, 1)
    monkeypatch.setattr(pool, "limit", lambda: 1)
    original = Path.unlink
    failures = []

    def transient(path, *args, **kwargs):
        if path.name == "probe_0.lock" and not failures:
            failures.append(True)
            raise PermissionError("file is temporarily in use")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", transient)
    with pool.acquire():
        pass
    assert failures
    assert not (tmp_path / "probe_0.lock").exists()


def test_audio_probe_slot_timeout_is_not_treated_as_bad_audio(monkeypatch, tmp_path):
    from contextlib import contextmanager

    @contextmanager
    def blocked(**_kwargs):
        raise TimeoutError("media probe busy")
        yield

    monkeypatch.setattr(concurrency, "media_probe_slot", blocked)
    audio = tmp_path / "cached.mp3"
    audio.write_bytes(b"keep")
    with pytest.raises(TimeoutError):
        tts._audio_duration(audio)
    assert audio.read_bytes() == b"keep"


def test_audio_probe_subprocess_timeout_propagates(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "run", lambda *_args, **_kwargs: (_ for _ in ()).throw(
        subprocess.TimeoutExpired("ffprobe", 20)
    ))
    from contextlib import nullcontext
    monkeypatch.setattr(concurrency, "media_probe_slot", lambda **_kwargs: nullcontext())
    with pytest.raises(tts.AudioProbeTimeout):
        tts._audio_duration(tmp_path / "cached.mp3")


def test_waveform_slot_timeout_is_infrastructure_failure(monkeypatch, tmp_path):
    from contextlib import contextmanager

    @contextmanager
    def blocked(**_kwargs):
        raise TimeoutError("ffmpeg slot busy")
        yield

    monkeypatch.setattr(pipeline_runner, "ffmpeg_slot", blocked)
    with pytest.raises(pipeline_runner.AudioValidationInfrastructureError):
        pipeline_runner._audio_waveform_stats(tmp_path / "cached.mp3", 1)


def test_parallel_slot_use_respects_limit(monkeypatch, tmp_path):
    monkeypatch.setattr(concurrency, "LOCK_DIR", tmp_path)
    pool = concurrency.SlotPool("probe", "unused", 2, 2)
    monkeypatch.setattr(pool, "limit", lambda: 2)
    active = 0
    highest = 0
    guard = threading.Lock()

    def use_slot(_index):
        nonlocal active, highest
        with pool.acquire(timeout_seconds=15):
            with guard:
                active += 1
                highest = max(highest, active)
            time.sleep(0.01)
            with guard:
                active -= 1

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(use_slot, range(24)))
    assert highest <= 2
    assert not list(tmp_path.glob("*.lock"))


def test_queue_dispatchers_do_not_enter_capacity_check_together(monkeypatch, tmp_path):
    monkeypatch.setattr(concurrency, "LOCK_DIR", tmp_path)
    active = 0
    highest = 0
    guard = threading.Lock()

    def dispatch(**_kwargs):
        nonlocal active, highest
        with guard:
            active += 1
            highest = max(highest, active)
        time.sleep(0.05)
        with guard:
            active -= 1
        return None

    monkeypatch.setattr(pipeline_runner, "_start_next_queued_job_locked", dispatch)
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(lambda _: pipeline_runner.start_next_queued_job(), range(4)))
    assert highest == 1
