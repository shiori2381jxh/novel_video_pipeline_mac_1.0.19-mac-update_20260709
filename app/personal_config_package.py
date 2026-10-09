"""Export and restore a private, full personal configuration package."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import uuid
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from app.config import DATA_DIR


PERSONAL_CONFIG_EXTENSION = ".novelvideoconfig"
MANIFEST_NAME = "personal_config_manifest.json"
MANIFEST_VERSION = 1
_OPTIONAL_DIRS = ("profiles", "chrome_debug_profiles", "pronunciation_dictionaries")


def _package_error(message: str) -> ValueError:
    return ValueError(f"个人配置包无效：{message}")


def _member_allowed(name: str) -> bool:
    path = PurePosixPath(name)
    if not name or path.is_absolute() or ".." in path.parts or "\\" in name:
        return False
    if name in {MANIFEST_NAME, "settings.json"}:
        return True
    return len(path.parts) >= 2 and path.parts[0] in _OPTIONAL_DIRS


def _write_tree(archive: zipfile.ZipFile, source: Path, package_root: str) -> list[str]:
    entries: list[str] = []
    if not source.exists():
        return entries
    for item in sorted(source.rglob("*")):
        if not item.is_file():
            continue
        relative = item.relative_to(source).as_posix()
        name = f"{package_root}/{relative}"
        archive.write(item, name)
        entries.append(name)
    return entries


def export_personal_config_package(destination: Path, *, data_dir: Path = DATA_DIR) -> Path:
    """Create a private snapshot of settings, profiles, browser data and dictionaries."""
    destination = Path(destination)
    if destination.suffix.lower() != PERSONAL_CONFIG_EXTENSION:
        destination = destination.with_suffix(PERSONAL_CONFIG_EXTENSION)
    settings = data_dir / "settings.json"
    if not settings.exists():
        raise FileNotFoundError("找不到 data/settings.json，无法导出个人配置。")
    try:
        loaded_settings = json.loads(settings.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"当前 settings.json 无法读取：{exc}") from exc
    if not isinstance(loaded_settings, dict):
        raise ValueError("当前 settings.json 格式无效。")

    destination.parent.mkdir(parents=True, exist_ok=True)
    entries = ["settings.json"]
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(settings, "settings.json")
        for directory in _OPTIONAL_DIRS:
            entries.extend(_write_tree(archive, data_dir / directory, directory))
        manifest = {
            "version": MANIFEST_VERSION,
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "entries": sorted(entries),
        }
        archive.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
    return destination


def inspect_personal_config_package(package_path: Path) -> dict[str, Any]:
    """Validate a package before any target data is backed up or replaced."""
    package_path = Path(package_path)
    if not package_path.is_file():
        raise _package_error("找不到文件")
    try:
        with zipfile.ZipFile(package_path) as archive:
            names = [info.filename for info in archive.infolist() if not info.is_dir()]
            if len(names) != len(set(names)):
                raise _package_error("包含重复文件")
            if any(not _member_allowed(name) for name in names):
                raise _package_error("包含不允许的文件路径")
            if MANIFEST_NAME not in names or "settings.json" not in names:
                raise _package_error("缺少清单或 settings.json")
            try:
                manifest = json.loads(archive.read(MANIFEST_NAME).decode("utf-8"))
                settings = json.loads(archive.read("settings.json").decode("utf-8"))
            except Exception as exc:
                raise _package_error(f"JSON 无法读取（{exc}）") from exc
            if not isinstance(manifest, dict) or manifest.get("version") != MANIFEST_VERSION:
                raise _package_error("不支持的版本")
            if not isinstance(settings, dict):
                raise _package_error("settings.json 必须是 JSON 对象")
            expected = manifest.get("entries")
            actual = sorted(name for name in names if name != MANIFEST_NAME)
            if not isinstance(expected, list) or sorted(expected) != actual:
                raise _package_error("清单与文件不一致")
            profile_names = []
            for name in actual:
                if name.startswith("profiles/"):
                    try:
                        profile = json.loads(archive.read(name).decode("utf-8"))
                    except Exception as exc:
                        raise _package_error(f"{name} 无法读取（{exc}）") from exc
                    if not isinstance(profile, dict):
                        raise _package_error(f"{name} 必须是 JSON 对象")
                    profile_names.append(PurePosixPath(name).stem)
    except zipfile.BadZipFile as exc:
        raise _package_error("不是有效 ZIP 文件") from exc
    return {"profile_count": len(profile_names), "profiles": profile_names, "entries": actual}


def _backup_target(source: Path, backup_root: Path) -> None:
    if not source.exists():
        return
    destination = backup_root / source.name
    if source.is_dir():
        shutil.copytree(source, destination)
    else:
        shutil.copy2(source, destination)


def install_personal_config_package(
    package_path: Path, *, data_dir: Path = DATA_DIR, timestamp: str | None = None
) -> dict[str, Path]:
    """Install a validated package, retaining a timestamped backup of prior data."""
    info = inspect_personal_config_package(package_path)
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    stamp = timestamp or datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = data_dir / "backups" / f"personal_config_import_{stamp}"
    if backup_dir.exists():
        raise FileExistsError(f"备份目录已存在：{backup_dir}")

    staging_root = Path(tempfile.mkdtemp(prefix=".personal_config_stage_", dir=data_dir.parent))
    rollback_paths: list[tuple[Path, Path]] = []
    target_paths = [data_dir / "settings.json", *(data_dir / name for name in _OPTIONAL_DIRS)]
    try:
        with zipfile.ZipFile(package_path) as archive:
            for name in info["entries"]:
                destination = staging_root / PurePosixPath(name)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(archive.read(name))

        backup_dir.mkdir(parents=True)
        for target in target_paths:
            _backup_target(target, backup_dir)

        for target in target_paths:
            staged = staging_root / target.name
            rollback = target.parent / f".{target.name}.personal_config_rollback_{uuid.uuid4().hex}"
            if target.exists():
                os.replace(target, rollback)
                rollback_paths.append((target, rollback))
            if staged.exists():
                os.replace(staged, target)
        for _target, rollback in rollback_paths:
            if rollback.is_dir():
                shutil.rmtree(rollback)
            elif rollback.exists():
                rollback.unlink()
    except Exception:
        for target, rollback in reversed(rollback_paths):
            if target.exists():
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
            if rollback.exists():
                os.replace(rollback, target)
        raise
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)
    return {"backup_dir": backup_dir, "settings_file": data_dir / "settings.json"}
