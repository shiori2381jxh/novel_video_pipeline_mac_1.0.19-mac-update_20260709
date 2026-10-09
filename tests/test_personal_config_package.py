import json
import zipfile
from pathlib import Path

import pytest

from app.personal_config_package import (
    export_personal_config_package,
    inspect_personal_config_package,
    install_personal_config_package,
)


def _make_data(root: Path, *, key: str, profile: str, cookie: bytes) -> Path:
    (root / "profiles").mkdir(parents=True)
    (root / "chrome_debug_profiles" / "Account 1").mkdir(parents=True)
    (root / "pronunciation_dictionaries").mkdir()
    (root / "settings.json").write_text(json.dumps({"ai_api_key": key}), encoding="utf-8")
    (root / "profiles" / f"{profile}.json").write_text(json.dumps({"name": profile}), encoding="utf-8")
    (root / "chrome_debug_profiles" / "Account 1" / "Cookies").write_bytes(cookie)
    (root / "pronunciation_dictionaries" / f"{profile}.txt").write_text("词=よみ", encoding="utf-8")
    return root


def test_export_contains_only_personal_data(tmp_path):
    data = _make_data(tmp_path / "data", key="sk-private", profile="我的方案", cookie=b"login")
    (data / "jobs").mkdir()
    (data / "jobs" / "excluded.txt").write_text("no", encoding="utf-8")

    package = export_personal_config_package(tmp_path / "mine.novelvideoconfig", data_dir=data)

    assert inspect_personal_config_package(package)["profile_count"] == 1
    with zipfile.ZipFile(package) as archive:
        assert "settings.json" in archive.namelist()
        assert "profiles/我的方案.json" in archive.namelist()
        assert "chrome_debug_profiles/Account 1/Cookies" in archive.namelist()
        assert "pronunciation_dictionaries/我的方案.txt" in archive.namelist()
        assert not any(name.startswith("jobs/") for name in archive.namelist())


@pytest.mark.parametrize("name", ["../settings.json", "/settings.json", "jobs/secret.txt"])
def test_inspect_rejects_unsafe_or_unknown_members(tmp_path, name):
    package = tmp_path / "bad.novelvideoconfig"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("personal_config_manifest.json", '{"version": 1}')
        archive.writestr(name, "bad")

    with pytest.raises(ValueError, match="个人配置包"):
        inspect_personal_config_package(package)


def test_install_replaces_data_after_backup(tmp_path):
    source = _make_data(tmp_path / "source", key="sk-new", profile="新方案", cookie=b"new")
    target = _make_data(tmp_path / "target", key="sk-old", profile="旧方案", cookie=b"old")
    package = export_personal_config_package(tmp_path / "mine.novelvideoconfig", data_dir=source)

    result = install_personal_config_package(package, data_dir=target, timestamp="20261009_120000")

    assert "sk-new" in (target / "settings.json").read_text(encoding="utf-8")
    assert (target / "profiles" / "新方案.json").exists()
    assert (target / "chrome_debug_profiles" / "Account 1" / "Cookies").read_bytes() == b"new"
    assert "sk-old" in (result["backup_dir"] / "settings.json").read_text(encoding="utf-8")
    assert (result["backup_dir"] / "profiles" / "旧方案.json").exists()


def test_invalid_package_leaves_target_and_creates_no_backup(tmp_path):
    target = _make_data(tmp_path / "target", key="sk-old", profile="旧方案", cookie=b"old")
    bad = tmp_path / "bad.novelvideoconfig"
    bad.write_bytes(b"not a zip")

    with pytest.raises(ValueError, match="个人配置包"):
        install_personal_config_package(bad, data_dir=target)

    assert "sk-old" in (target / "settings.json").read_text(encoding="utf-8")
    assert not (target / "backups").exists()
