from types import SimpleNamespace

from app import gui


def test_stop_all_uploads_only_stops_upload_workers_and_cancels_browser_jobs(monkeypatch):
    stopped = []
    messages = []
    browser_job = SimpleNamespace(cancelled=False)
    fake_gui = SimpleNamespace(
        _active_browser_upload_jobs={"complete-job": browser_job},
        _script_upload_running=True,
        _script_publish_paused=False,
        _upload_stop_generation=0,
        _refresh_jobs=lambda: messages.append("refreshed"),
        _update_log=lambda: messages.append("log-updated"),
    )

    monkeypatch.setattr(
        gui.pr,
        "list_jobs",
        lambda limit: [
            {"job_id": "upload-job"},
            {"job_id": "tts-job"},
            {"job_id": "finished-job"},
        ],
    )
    monkeypatch.setattr(
        gui.pr,
        "load_status",
        lambda job_id: {
            "upload-job": {"worker_alive": True, "stage": "upload"},
            "tts-job": {"worker_alive": True, "stage": "tts"},
            "finished-job": {"worker_alive": False, "stage": "upload"},
        }[job_id],
    )
    monkeypatch.setattr(gui.pr, "stop_job", lambda job_id: stopped.append(job_id))
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *args: True)
    monkeypatch.setattr(gui.messagebox, "showinfo", lambda *args: messages.append(args))
    monkeypatch.setattr(gui.messagebox, "showerror", lambda *args: messages.append(args))

    gui.PipelineGUI._stop_all_uploads(fake_gui)

    assert stopped == ["upload-job"]
    assert browser_job.cancelled is True
    assert fake_gui._script_publish_paused is True
    assert fake_gui._upload_stop_generation == 1
    assert messages[:2] == ["refreshed", "log-updated"]


def test_upload_batch_generation_detects_a_stop_request():
    fake_gui = SimpleNamespace(_upload_stop_generation=3)

    assert gui.PipelineGUI._upload_batch_should_stop(fake_gui, 3) is False
    fake_gui._upload_stop_generation = 4
    assert gui.PipelineGUI._upload_batch_should_stop(fake_gui, 3) is True
