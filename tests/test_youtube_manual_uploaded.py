from datetime import datetime

import pytest

from app import gui
from app import script_publish_scheduler as scheduler


def test_youtube_context_column_detection_uses_visible_tree_column():
    class Tree:
        def identify_column(self, _x):
            return "#3"

        def column(self, column, option):
            assert (column, option) == ("#3", "id")
            return "youtube"

    app = object.__new__(gui.PipelineGUI)
    app.job_tree = Tree()

    assert app._is_youtube_context_column(type("Event", (), {"x": 30})()) is True


def test_manual_uploaded_status_is_displayed_without_a_youtube_url(monkeypatch, tmp_path):
    app = object.__new__(gui.PipelineGUI)
    monkeypatch.setattr(gui.pr, "job_dir_for", lambda _job_id: tmp_path / "job")

    assert app._youtube_queue_status("story", {"youtube_manually_marked_uploaded": True}) == "✓ 上传成功"


def test_mark_selected_jobs_uploaded_persists_status_and_log(monkeypatch, tmp_path):
    app = object.__new__(gui.PipelineGUI)
    monkeypatch.setattr(app, "_selected_job_ids", lambda: ["story", "story_2"])
    monkeypatch.setattr(gui.pr, "job_dir_for", lambda job_id: tmp_path / job_id)
    writes = []
    logs = []
    refreshed = []
    monkeypatch.setattr(gui.pr, "write_status", lambda path, **values: writes.append((path, values)))
    monkeypatch.setattr(gui.pr, "append_log", lambda path, message: logs.append((path, message)))
    monkeypatch.setattr(app, "_refresh_jobs", lambda: refreshed.append(True))

    app._mark_selected_jobs_youtube_uploaded()

    assert [values for _path, values in writes] == [
        {"youtube_manually_marked_uploaded": True, "upload_error": ""},
        {"youtube_manually_marked_uploaded": True, "upload_error": ""},
    ]
    assert len(logs) == 2
    assert refreshed == [True]


def test_script_scheduler_skips_manually_marked_uploaded_jobs():
    rows = scheduler._ordered_candidates(
        [
            ("uploaded", {"youtube_manually_marked_uploaded": True}),
            ("pending", {"title": "待上传"}),
        ]
    )

    assert [job_id for job_id, *_rest in rows] == ["pending"]


def test_youtube_schedule_enqueue_marks_job_as_waiting(monkeypatch, tmp_path):
    """A newly appended batch must remain waiting instead of claiming upload state."""
    app = object.__new__(gui.PipelineGUI)
    writes = []
    monkeypatch.setattr(gui.youtube_schedule_queue, "enqueue", lambda entries: entries)
    monkeypatch.setattr(gui.pr, "job_dir_for", lambda job_id: tmp_path / job_id)
    monkeypatch.setattr(gui.pr, "write_status", lambda _path, **values: writes.append(values))

    app._enqueue_youtube_schedule_requests(
        ["later"], [datetime(2030, 1, 2, 18, 0)], "cfg", "channel", "Asia/Tokyo",
        True, False, -5, False,
    )

    assert writes == [{
        "publish_schedule_mode": "youtube",
        "publish_scheduled_at": "2030-01-02T18:00",
        "publish_schedule_profile": "channel",
        "publish_config_profile": "cfg",
        "publish_schedule_timezone": "Asia/Tokyo",
        "publish_schedule_state": "queued",
        "publish_schedule_error": "",
    }]


def test_youtube_queue_status_prefers_waiting_over_stale_upload_error(monkeypatch, tmp_path):
    """A historical error cannot mislabel an intentionally queued upload as failed."""
    app = object.__new__(gui.PipelineGUI)
    monkeypatch.setattr(gui.pr, "job_dir_for", lambda _job_id: tmp_path / "job")

    assert app._youtube_queue_status(
        "story", {"publish_schedule_state": "queued", "upload_error": "old error"},
    ) == "预约队列中"


def test_youtube_queue_status_shows_actual_submit_failure(monkeypatch, tmp_path):
    """Only a real submit exception, not a queue wait, is shown as a failure."""
    app = object.__new__(gui.PipelineGUI)
    monkeypatch.setattr(gui.pr, "job_dir_for", lambda _job_id: tmp_path / "job")

    assert app._youtube_queue_status("story", {"publish_schedule_state": "failed"}) == "定时提交失败"


def test_youtube_schedule_queue_does_not_start_second_submitter(monkeypatch):
    """A later poll must not create a second browser submitter while one runs."""
    app = object.__new__(gui.PipelineGUI)
    app._youtube_schedule_submission_running = True
    called = []
    monkeypatch.setattr(gui.youtube_schedule_queue, "next_pending", lambda: called.append(True))

    app._run_youtube_schedule_queue_once()

    assert called == []


def test_youtube_schedule_queue_write_failure_does_not_leave_runner_busy(monkeypatch):
    """A transient queue-file error must not freeze every later submission."""
    app = object.__new__(gui.PipelineGUI)
    app._youtube_schedule_submission_running = False
    app._youtube_schedule_submission_entry_id = ""
    app._script_publish_paused = False
    monkeypatch.setattr(gui.youtube_schedule_queue, "next_pending", lambda: {
        "id": "entry", "job_id": "story", "publish_main": True,
    })
    monkeypatch.setattr(
        gui.youtube_schedule_queue,
        "update_item",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("queue disk error")),
    )

    with pytest.raises(OSError, match="queue disk error"):
        app._run_youtube_schedule_queue_once()

    assert app._youtube_schedule_submission_running is False
    assert app._youtube_schedule_submission_entry_id == ""


def test_youtube_schedule_runner_marks_short_only_item_as_submitting(monkeypatch, tmp_path):
    """A Short-only request must use the same serial queue and its own status field."""
    app = object.__new__(gui.PipelineGUI)
    app._youtube_schedule_submission_running = False
    app._youtube_schedule_submission_entry_id = ""
    app._script_publish_paused = False
    writes = []
    updates = []

    class Thread:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            pass

    monkeypatch.setattr(gui.youtube_schedule_queue, "next_pending", lambda: {
        "id": "short-entry", "job_id": "story", "publish_main": False, "publish_short": True,
    })
    monkeypatch.setattr(gui.youtube_schedule_queue, "update_item", lambda _id, **values: updates.append(values))
    monkeypatch.setattr(gui.pr, "job_dir_for", lambda _job_id: tmp_path / "job")
    monkeypatch.setattr(gui.pr, "write_status", lambda _path, **values: writes.append(values))
    monkeypatch.setattr(gui.threading, "Thread", Thread)

    app._run_youtube_schedule_queue_once()

    assert updates == [{"state": "submitting", "last_error": ""}]
    assert writes == [{"short_schedule_state": "submitting", "short_upload_error": ""}]


def test_youtube_combined_submit_preserves_main_success_when_short_fails(monkeypatch, tmp_path):
    """Retrying an incomplete combined request must never submit its successful main video again."""
    app = object.__new__(gui.PipelineGUI)
    app._upload_stop_generation = 0
    app._active_browser_upload_jobs = {}
    app._finish_youtube_schedule_submission = lambda: None
    updates = []
    writes = []

    class Root:
        @staticmethod
        def after(_delay, callback):
            callback()

    class UploadJob:
        def is_cancelled(self):
            return False

    app.root = Root()
    monkeypatch.setattr(gui.browser_upload, "_Job", UploadJob)
    monkeypatch.setattr(gui.config, "load_profile", lambda _name: None)
    monkeypatch.setattr(gui.config, "set", lambda _key, _value: None)
    monkeypatch.setattr(gui.pr, "job_dir_for", lambda _job_id: tmp_path / "job")
    monkeypatch.setattr(gui.pr, "append_log", lambda *_args: None)
    monkeypatch.setattr(gui.pr, "upload_completed_job", lambda *_args, **_kwargs: "https://youtu.be/main")
    monkeypatch.setattr(gui.pr, "upload_completed_short_job", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("short down")))
    monkeypatch.setattr(gui.pr, "_read_json", lambda *_args: {"title": "main title"})
    monkeypatch.setattr(gui.pr, "write_status", lambda _path, **values: writes.append(values))
    monkeypatch.setattr(gui.youtube_schedule_queue, "update_item", lambda _id, **values: updates.append(values))

    app._submit_youtube_schedule_item({
        "id": "combined", "job_id": "story", "configuration_name": "cfg", "profile_name": "channel",
        "scheduled_at": "2030-01-02T18:00", "timezone": "Asia/Tokyo",
        "publish_main": True, "publish_short": True, "short_offset_minutes": -5,
    })

    assert {"main_scheduled": True} in updates
    assert {"state": "failed", "last_error": "short down"} in updates
    assert any(values.get("publish_schedule_state") == "scheduled" for values in writes)
    assert any(values.get("short_schedule_state") == "failed" for values in writes)
    assert not any(values.get("publish_schedule_state") == "failed" for values in writes)


def test_youtube_short_only_recovery_checks_only_its_short_receipt(monkeypatch, tmp_path):
    """An already-scheduled main video is not needed to prove a Short-only queue item completed."""
    app = object.__new__(gui.PipelineGUI)
    monkeypatch.setattr(gui.pr, "job_dir_for", lambda _job_id: tmp_path / "job")
    monkeypatch.setattr(
        gui.pr, "_read_json",
        lambda path, _default: {"schedule_status": "scheduled"} if "short_upload_result" in str(path) else {},
    )

    assert app._youtube_schedule_receipt_exists({"job_id": "story", "publish_main": False, "publish_short": True})


def test_short_queue_status_shows_its_pending_youtube_schedule(monkeypatch, tmp_path):
    """A queued Short-only upload must not look as though its schedule was already submitted."""
    app = object.__new__(gui.PipelineGUI)
    monkeypatch.setattr(gui.pr, "job_dir_for", lambda _job_id: tmp_path / "job")

    assert app._short_queue_status("story", {"short_schedule_state": "queued"}) == "Short 预约队列中"


def test_stop_uploads_pauses_a_youtube_schedule_submitter_without_a_browser_handle(monkeypatch):
    """The stop button must cover the small gap before the browser job is registered."""
    app = object.__new__(gui.PipelineGUI)
    app._active_browser_upload_jobs = {}
    app._script_upload_running = False
    app._youtube_schedule_submission_running = True
    app._upload_stop_generation = 4
    app._script_publish_paused = False
    confirmations = []
    notices = []
    monkeypatch.setattr(gui.pr, "list_jobs", lambda **_kwargs: [])
    monkeypatch.setattr(gui.messagebox, "showinfo", lambda *args, **_kwargs: notices.append(args))
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda _title, text: confirmations.append(text) or True)
    monkeypatch.setattr(app, "_refresh_jobs", lambda: None)
    monkeypatch.setattr(app, "_update_log", lambda: None)

    app._stop_all_uploads()

    assert app._upload_stop_generation == 5
    assert app._script_publish_paused is True
    assert len(confirmations) == 1
    assert "油管内定时" in confirmations[0]
    assert notices[0][0] == "已停止上传"


def test_youtube_schedule_review_can_requeue_only_the_incomplete_short(monkeypatch, tmp_path):
    """After Studio is checked, a partial combined item resumes without repeating its confirmed main upload."""
    app = object.__new__(gui.PipelineGUI)
    writes = []
    updates = []
    app._selected_job_ids = lambda: ["story"]
    monkeypatch.setattr(gui.youtube_schedule_queue, "load_items", lambda: [{
        "id": "review", "job_id": "story", "state": "needs_review",
        "publish_main": True, "publish_short": True, "main_scheduled": True,
    }])
    monkeypatch.setattr(gui.youtube_schedule_queue, "update_item", lambda entry_id, **values: updates.append((entry_id, values)))
    monkeypatch.setattr(gui.pr, "job_dir_for", lambda _job_id: tmp_path / "job")
    monkeypatch.setattr(gui.pr, "write_status", lambda _path, **values: writes.append(values))
    monkeypatch.setattr(gui.messagebox, "askyesnocancel", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(gui.messagebox, "showinfo", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(gui.messagebox, "showwarning", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(app, "_refresh_jobs", lambda: None)

    app._resolve_selected_youtube_schedule_review()

    assert updates == [("review", {"state": "queued", "last_error": ""})]
    assert writes == [{"short_schedule_state": "queued", "short_upload_error": ""}]


def test_youtube_schedule_recovery_marks_unconfirmed_item_for_review(monkeypatch, tmp_path):
    """An interrupted Studio submission must stop the queue instead of duplicating it."""
    app = object.__new__(gui.PipelineGUI)
    app._youtube_schedule_submission_running = True
    writes = []
    monkeypatch.setattr(
        gui.youtube_schedule_queue,
        "recover_interrupted",
        lambda _receipt_lookup: [{
            "job_id": "uncertain", "state": "needs_review", "last_error": "check Studio", "publish_main": True,
        }],
    )
    monkeypatch.setattr(gui.pr, "job_dir_for", lambda _job_id: tmp_path / "job")
    monkeypatch.setattr(gui.pr, "write_status", lambda _path, **values: writes.append(values))

    app._recover_youtube_schedule_queue()

    assert app._youtube_schedule_submission_running is False
    assert writes == [{"publish_schedule_state": "needs_review", "publish_schedule_error": "check Studio"}]
