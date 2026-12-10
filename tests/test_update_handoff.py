import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import updater
from app.update_tab import UpdateTab
from scripts import apply_update
from test_apply_update import _make_install, _make_zip


def _logs(target):
    return list((target / "data" / "updates").glob("update_launch_*.json"))


def test_popen_failure_keeps_gui_open_and_records_traceback(tmp_path, monkeypatch):
    target = _make_install(tmp_path / "installed")
    archive = _make_zip(tmp_path)
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(OSError("launch denied")))
    with pytest.raises(updater.UpdateError, match="launch denied"):
        updater.launch_update(archive, "1.2.0", target)
    record = json.loads(_logs(target)[0].read_text(encoding="utf-8"))
    assert record["status"] == "failure"
    assert "OSError: launch denied" in record["traceback"]
    assert record["interpreter"] and record["command"] and record["cwd"]


def test_no_receipt_times_out_and_cancels(tmp_path, monkeypatch):
    target = _make_install(tmp_path / "installed")
    archive = _make_zip(tmp_path)
    process = SimpleNamespace(pid=12345, poll=lambda: None, terminate=lambda: None)
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *a, **k: process)
    clock = iter([0, 20])
    monkeypatch.setattr(updater.time, "monotonic", lambda: next(clock))
    with pytest.raises(updater.UpdateError, match="超时"):
        updater.launch_update(archive, "1.2.0", target)
    record_path = next(p for p in _logs(target) if not p.name.endswith("_cancel.json"))
    assert json.loads(record_path.read_text(encoding="utf-8"))["status"] == "failure"
    assert list((target / "data/updates").glob("*_cancel.json"))


def test_launch_returns_only_after_started_receipt(tmp_path, monkeypatch):
    target = _make_install(tmp_path / "installed")
    archive = _make_zip(tmp_path)
    def popen(args, **kwargs):
        receipt = Path(args[args.index("--status-file") + 1])
        receipt.write_text(json.dumps({"status": "started", "version": "1.2.0"}), encoding="utf-8")
        return SimpleNamespace(pid=321, poll=lambda: None)
    monkeypatch.setattr(updater.subprocess, "Popen", popen)
    updater.launch_update(archive, "1.2.0", target)
    record = next(p for p in _logs(target) if not p.name.endswith("_status.json"))
    assert json.loads(record.read_text(encoding="utf-8"))["status"] == "started"


def test_gui_does_not_close_on_launch_failure(tmp_path, monkeypatch):
    import app.update_tab as tab_module
    closed, errors = [], []
    frame = SimpleNamespace(after=lambda delay, fn: fn(), winfo_toplevel=lambda: SimpleNamespace(destroy=lambda: closed.append(True)))
    tab = UpdateTab.__new__(UpdateTab)
    tab.frame = frame
    tab._info = SimpleNamespace(version="1.2.0")
    tab._busy = lambda *a: None
    tab._progress = {}
    tab._status = SimpleNamespace(config=lambda **kw: None)
    tab._fail = lambda message: errors.append(message)
    monkeypatch.setattr(tab_module.messagebox, "askyesno", lambda *a: True)
    monkeypatch.setattr(tab_module.messagebox, "showerror", lambda *a: None)
    monkeypatch.setattr(updater, "launch_update", lambda *a: (_ for _ in ()).throw(updater.UpdateError("failed")))
    monkeypatch.setattr(tab_module.threading, "Thread", lambda target, daemon: SimpleNamespace(start=target))
    tab._download_done(tmp_path / "update.zip")
    assert errors == ["failed"]
    assert not closed


def test_real_child_waits_then_applies_and_writes_success(tmp_path):
    target = _make_install(tmp_path / "installed")
    archive = _make_zip(tmp_path)
    repo = Path(__file__).resolve().parents[1]
    shutil.copy2(repo / "scripts/apply_update.py", target / "scripts/apply_update.py")
    shutil.copy2(repo / "app/update_platform.py", target / "app/update_platform.py")
    (target / "app/__init__.py").write_text("", encoding="utf-8")
    receipt = target / "data/updates/receipt.json"
    parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.5)"])
    child = subprocess.Popen([sys.executable, "-c", "from scripts import apply_update as a; a.ensure_windows_desktop_shortcut=lambda root: None; raise SystemExit(a.main())", "--zip", str(archive),
                              "--target", str(target), "--version", "1.2.0", "--parent-pid", str(parent.pid),
                              "--status-file", str(receipt)], cwd=target, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 10
        while not receipt.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert json.loads(receipt.read_text(encoding="utf-8"))["status"] == "started"
        assert (target / "app/gui.py").read_text(encoding="utf-8") == "OLD_GUI = True\n"
        output = child.communicate(timeout=30)[0]
        assert child.returncode == 0, output.decode(errors="replace")
        result = json.loads(receipt.read_text(encoding="utf-8"))
        assert result["status"] == "success" and result["version"] == "1.2.0"
        assert Path(result["log_path"]).is_file()
        assert json.loads((target / "data/updates/last_update.json").read_text(encoding="utf-8"))["version"] == "1.2.0"
    finally:
        if child.poll() is None:
            child.terminate()
        if parent.poll() is None:
            parent.terminate()


def test_failed_update_restores_files_and_user_data(tmp_path, monkeypatch):
    target = _make_install(tmp_path / "installed")
    for path in (target / "data/profiles/a.json", target / "data/jobs/a.json"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("user data", encoding="utf-8")
    archive = _make_zip(tmp_path)
    before = {p: p.read_bytes() for p in [target / "app/gui.py", target / "data/settings.json", target / "data/profiles/a.json", target / "data/jobs/a.json"]}
    real_replace = apply_update.replace_path
    calls = 0
    def fail_once(src, dst):
        nonlocal calls
        calls += 1
        if calls == 4:
            raise OSError("injected failure")
        return real_replace(src, dst)
    monkeypatch.setattr(apply_update, "replace_path", fail_once)
    with pytest.raises(OSError, match="injected"):
        apply_update.apply_update(archive, target, "1.2.0", 0)
    assert all(p.read_bytes() == contents for p, contents in before.items())


def test_child_records_failure_phase_and_traceback(tmp_path, monkeypatch):
    target = _make_install(tmp_path / "installed")
    receipt = target / "data/updates/status.json"
    monkeypatch.setattr(sys, "argv", ["apply_update", "--zip", str(tmp_path / "missing.zip"),
                                      "--target", str(target), "--version", "1.2.0", "--status-file", str(receipt)])
    assert apply_update.main() == 1
    result = json.loads(receipt.read_text(encoding="utf-8"))
    assert result["status"] == "failure"
    assert result["phase"] == "extract_and_validate"
    assert result["exception_type"] == "FileNotFoundError"
    assert "Traceback" in result["traceback"]
    assert Path(result["log_path"]).is_file()


@pytest.mark.skipif(os.name != "nt", reason="Windows extended paths")
def test_update_supports_deep_windows_installation(tmp_path, monkeypatch):
    target = _make_install(tmp_path / ("deep_" * 12) / "installed")
    archive = _make_zip(tmp_path)
    monkeypatch.setattr(apply_update, "ensure_windows_desktop_shortcut", lambda root: None)
    apply_update.apply_update(archive, target, "1.2.0", 0)
    assert (target / "app/gui.py").read_text(encoding="utf-8") == "NEW_GUI = True\n"
