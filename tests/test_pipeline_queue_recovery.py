from __future__ import annotations

import json

from app import pipeline_runner


def _write_status(job_dir, *, stage: str, worker_pid: int) -> None:
    (job_dir / "status.json").write_text(
        json.dumps({"job_id": job_dir.name, "stage": stage, "worker_pid": worker_pid}),
        encoding="utf-8",
    )
    (job_dir / "worker.pid").write_text(str(worker_pid), encoding="ascii")


def test_recover_interrupted_active_worker_marks_job_failed(monkeypatch, tmp_path):
    jobs_dir = tmp_path / "jobs"
    job_dir = jobs_dir / "interrupted"
    job_dir.mkdir(parents=True)
    _write_status(job_dir, stage="tts", worker_pid=12345)
    monkeypatch.setattr(pipeline_runner, "JOBS_DIR", jobs_dir)
    monkeypatch.setattr(pipeline_runner, "pid_alive", lambda _pid: False)

    assert pipeline_runner.recover_interrupted_workers() == ["interrupted"]

    status = json.loads((job_dir / "status.json").read_text(encoding="utf-8"))
    assert status["stage"] == "failed"
    assert status["worker_pid"] is None
    assert "意外退出" in status["error"]
    assert not (job_dir / "worker.pid").exists()


def test_recover_interrupted_queued_worker_keeps_it_dispatchable(monkeypatch, tmp_path):
    jobs_dir = tmp_path / "jobs"
    job_dir = jobs_dir / "waiting"
    job_dir.mkdir(parents=True)
    _write_status(job_dir, stage="queued", worker_pid=54321)
    monkeypatch.setattr(pipeline_runner, "JOBS_DIR", jobs_dir)
    monkeypatch.setattr(pipeline_runner, "pid_alive", lambda _pid: False)

    assert pipeline_runner.recover_interrupted_workers() == ["waiting"]

    status = json.loads((job_dir / "status.json").read_text(encoding="utf-8"))
    assert status["stage"] == "queued"
    assert status["worker_pid"] is None
    assert not (job_dir / "worker.pid").exists()
