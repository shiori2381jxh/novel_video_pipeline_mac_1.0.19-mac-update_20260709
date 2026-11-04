import hashlib
import json
import zipfile

import pytest

from scripts import apply_update


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_install(root):
    (root / "app").mkdir(parents=True)
    (root / "app/gui.py").write_text("OLD_GUI = True\n", encoding="utf-8")
    (root / "scripts").mkdir()
    (root / "scripts/apply_update.py").write_text("# old\n", encoding="utf-8")
    (root / "requirements.txt").write_text("old\n", encoding="utf-8")
    return root


def _make_zip(root, *, include_gui=True):
    payload = root / "payload"
    (payload / "app").mkdir(parents=True)
    if include_gui:
        (payload / "app/gui.py").write_text("NEW_GUI = True\n", encoding="utf-8")
    (payload / "scripts").mkdir()
    (payload / "scripts/apply_update.py").write_text("# new\n", encoding="utf-8")
    (payload / "requirements.txt").write_text("new\n", encoding="utf-8")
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
