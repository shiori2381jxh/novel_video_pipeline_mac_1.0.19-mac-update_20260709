import hashlib
import json
import zipfile

import pytest

from app import updater


def _archive(tmp_path, *, platform="windows", contents=b"gui"):
    digest = hashlib.sha256(contents).hexdigest()
    manifest = {
        "platform": platform,
        "managed": {"app/gui.py": digest},
        "required_entrypoints": ["app/gui.py"],
    }
    archive = tmp_path / "update.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("payload/app/gui.py", contents)
        zf.writestr("payload/update-manifest.json", json.dumps(manifest))
    return archive


def test_preflight_rejects_the_other_platform_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "current_platform", lambda: "windows")

    with pytest.raises(updater.UpdateError, match="不匹配"):
        updater.validate_update_archive(_archive(tmp_path, platform="macos"))


def test_preflight_accepts_a_matching_verified_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "current_platform", lambda: "windows")

    updater.validate_update_archive(_archive(tmp_path))
