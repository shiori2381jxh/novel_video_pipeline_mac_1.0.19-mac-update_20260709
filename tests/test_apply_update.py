import hashlib
import json
import zipfile

import pytest

from scripts import apply_update


@pytest.fixture(autouse=True)
def no_real_desktop_shortcut(monkeypatch):
    """Keep update tests from creating a shortcut on the developer's desktop."""
    monkeypatch.setattr(apply_update, "ensure_windows_desktop_shortcut", lambda root: None)


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_install(root):
    (root / "app").mkdir(parents=True)
    (root / "app/gui.py").write_text("OLD_GUI = True\n", encoding="utf-8")
    (root / "scripts").mkdir()
    (root / "scripts/apply_update.py").write_text("# old\n", encoding="utf-8")
    (root / "requirements.txt").write_text("old\n", encoding="utf-8")
    (root / "启动.bat").write_text("@echo off\n", encoding="utf-8")
    (root / ".venv").mkdir()
    (root / ".venv/pyvenv.cfg").write_text("home = preserved\n", encoding="utf-8")
    (root / "data").mkdir()
    (root / "data/settings.json").write_text('{"machine": "local"}\n', encoding="utf-8")
    return root


def _make_zip(root, *, include_gui=True):
    payload = root / "payload"
    (payload / "app").mkdir(parents=True)
    if include_gui:
        (payload / "app/gui.py").write_text("NEW_GUI = True\n", encoding="utf-8")
    (payload / "scripts").mkdir()
    (payload / "scripts/apply_update.py").write_text("# new\n", encoding="utf-8")
    (payload / "requirements.txt").write_text("new\n", encoding="utf-8")
    (payload / "data").mkdir()
    (payload / "data/settings.json").write_text('{"machine": "release"}\n', encoding="utf-8")
    managed = {str(path.relative_to(payload)).replace("\\", "/"): _sha256(path)
               for path in payload.rglob("*") if path.is_file()}
    manifest = {"platform": apply_update.current_platform(), "managed": managed,
                "required_entrypoints": ["app/gui.py", "scripts/apply_update.py", "requirements.txt"]}
    (payload / "update-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    archive = root / "update.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for path in payload.rglob("*"):
            if path.is_file():
                zf.write(path, path.relative_to(payload))
    return archive


def test_invalid_package_does_not_change_existing_install(tmp_path):
    target = _make_install(tmp_path / "installed")
    old_gui = (target / "app/gui.py").read_bytes()

    with pytest.raises(RuntimeError, match="app/gui.py"):
        apply_update.apply_update(_make_zip(tmp_path, include_gui=False), target, "1.2.0", wait=0)

    assert (target / "app/gui.py").read_bytes() == old_gui


def test_transaction_failure_rolls_back_replaced_files(tmp_path, monkeypatch):
    target = _make_install(tmp_path / "installed")
    archive = _make_zip(tmp_path)
    old_gui = (target / "app/gui.py").read_bytes()
    real_replace = apply_update.replace_path
    calls = 0

    def fail_second_replace(src, dst):
        nonlocal calls
        calls += 1
        if calls == 4:
            raise OSError("injected failure")
        return real_replace(src, dst)

    monkeypatch.setattr(apply_update, "replace_path", fail_second_replace)
    with pytest.raises(OSError, match="injected"):
        apply_update.apply_update(archive, target, "1.2.0", wait=0)

    assert (target / "app/gui.py").read_bytes() == old_gui


def test_recovers_an_interrupted_transaction_before_a_future_update(tmp_path):
    target = _make_install(tmp_path / "installed")
    old_gui = (target / "app/gui.py").read_bytes()
    transaction = target / "data/updates/transaction_interrupted"
    rollback_gui = transaction / "rollback/app/gui.py"
    rollback_gui.parent.mkdir(parents=True)
    rollback_gui.write_bytes(old_gui)
    (target / "app/gui.py").write_text("PARTIAL_GUI = True\n", encoding="utf-8")
    (transaction / "journal.json").write_text(
        json.dumps(
            {
                "status": "in_progress",
                "entries": [{"relative": "app/gui.py", "had_original": True}],
            }
        ),
        encoding="utf-8",
    )

    apply_update.recover_interrupted_transactions(target)

    assert (target / "app/gui.py").read_bytes() == old_gui
    journal = json.loads((transaction / "journal.json").read_text(encoding="utf-8"))
    assert journal["status"] == "rollback_complete"


def test_update_preserves_virtual_environment_config(tmp_path):
    target = _make_install(tmp_path / "installed")
    before = (target / ".venv/pyvenv.cfg").read_bytes()

    apply_update.apply_update(_make_zip(tmp_path), target, "1.2.0", wait=0)

    assert (target / ".venv/pyvenv.cfg").read_bytes() == before
    assert (target / "data/settings.json").read_text(encoding="utf-8") == '{"machine": "local"}\n'


def test_wrong_platform_package_is_rejected_before_write(tmp_path, monkeypatch):
    target = _make_install(tmp_path / "installed")
    archive = _make_zip(tmp_path)
    monkeypatch.setattr(apply_update, "current_platform", lambda: "macos")

    with pytest.raises(RuntimeError, match="platform"):
        apply_update.apply_update(archive, target, "1.2.0", wait=0)


def test_successful_windows_update_creates_desktop_shortcut(tmp_path, monkeypatch):
    target = _make_install(tmp_path / "installed")
    calls = []
    monkeypatch.setattr(apply_update, "ensure_windows_desktop_shortcut", lambda root: calls.append(root))

    apply_update.apply_update(_make_zip(tmp_path), target, "1.2.0", wait=0)

    assert calls == [target]
