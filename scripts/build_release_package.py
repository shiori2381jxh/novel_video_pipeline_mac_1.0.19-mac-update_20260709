#!/usr/bin/env python3
"""Build scrubbed macOS or Windows release archives for GitHub Releases."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import stat
import subprocess
import time
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
COMMON_COPY_FILES = (
    "AGENTS.md",
    "README.md",
    "requirements.txt",
    "update.bat",
)
PLATFORM_COPY_FILES = {
    "macos": (
        "Install_Mac_Dependencies.command",
        "Install_VoxCPM.command",
        "Open_GUI.command",
    ),
    "windows": (
        "Install_Windows_Dependencies.bat",
        "Install_VoxCPM.bat",
        "Chrome调试模式启动.bat",
        "Seedance画布.bat",
        "启动.bat",
        "桌面GUI.bat",
    ),
}
COPY_DIRS = ("app", "assets", "docs", "scripts", "prompts", "vendor", "TTS试听")
IGNORE_DIRS = {"__pycache__", ".git", ".venv", "dist"}
IGNORE_SUFFIXES = {".pyc", ".pyo"}
IGNORE_FILES = {".DS_Store"}
MANIFEST_NAME = "update-manifest.json"


def required_entrypoints(target_platform: str) -> list[str]:
    if target_platform not in PLATFORM_COPY_FILES:
        raise RuntimeError(f"Unsupported release platform: {target_platform}")
    required = [
        "app/gui.py",
        "scripts/apply_update.py",
        *COMMON_COPY_FILES,
        *PLATFORM_COPY_FILES[target_platform],
    ]
    return list(dict.fromkeys(required))


def version() -> str:
    import sys

    sys.path.insert(0, str(ROOT))
    from app.version import VERSION

    return str(VERSION)


def source_commit() -> str:
    """Return the exact source commit used for both platform artifacts."""
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except Exception:
        return ""


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_update_manifest(staging: Path, *, version: str, platform: str, source_commit: str) -> dict:
    required = required_entrypoints(platform)
    managed = {
        path.relative_to(staging).as_posix(): file_sha256(path)
        for path in sorted(staging.rglob("*"))
        if path.is_file() and path.name != MANIFEST_NAME
    }
    missing = [relative for relative in required if relative not in managed]
    if missing:
        raise RuntimeError(f"Release is missing required files: {', '.join(missing)}")
    return {
        "schema_version": 1,
        "version": version,
        "platform": platform,
        "source_commit": source_commit,
        "managed": managed,
        "required_entrypoints": required,
    }


def verify_archive_manifest(zip_path: Path, expected_platform: str) -> dict:
    with zipfile.ZipFile(zip_path, "r") as zf:
        manifest_members = [name for name in zf.namelist() if name.endswith(MANIFEST_NAME)]
        if len(manifest_members) != 1:
            raise RuntimeError("Release archive must contain exactly one update manifest")
        manifest_member = manifest_members[0]
        prefix = manifest_member[: -len(MANIFEST_NAME)]
        manifest = json.loads(zf.read(manifest_member).decode("utf-8"))
        if manifest.get("platform") != expected_platform:
            raise RuntimeError("Release manifest platform does not match expected platform")
        for relative in manifest.get("required_entrypoints", []):
            if f"{prefix}{relative}" not in zf.namelist():
                raise RuntimeError(f"Release archive is missing required file: {relative}")
        for relative, expected_digest in manifest.get("managed", {}).items():
            member = f"{prefix}{relative}"
            try:
                actual_digest = hashlib.sha256(zf.read(member)).hexdigest()
            except KeyError as exc:
                raise RuntimeError(f"Release archive is missing managed file: {relative}") from exc
            if actual_digest != expected_digest:
                raise RuntimeError(f"Release archive digest mismatch: {relative}")
    return manifest


def api_key_fields() -> set[str]:
    import sys

    sys.path.insert(0, str(ROOT))
    from app.config import API_KEY_FIELDS

    return set(API_KEY_FIELDS)


def safe_slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("._-") or "release"


def copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def copy_directory(src_dir: Path, dst_dir: Path, *, required: bool = False) -> None:
    if not src_dir.is_dir():
        if required:
            raise RuntimeError(f"Missing required Windows configuration attachment: {src_dir}")
        return
    for src in src_dir.rglob("*"):
        if src.is_dir():
            continue
        rel_path = src.relative_to(src_dir)
        if any(part in IGNORE_DIRS for part in rel_path.parts):
            continue
        if src.name in IGNORE_FILES:
            continue
        if src.suffix in IGNORE_SUFFIXES:
            continue
        copy_file(src, dst_dir / rel_path)


def scrub_settings(data: dict) -> dict:
    cleaned = dict(data)
    for key in api_key_fields():
        cleaned.pop(key, None)
    for noisy in (
        "dependency_last_report",
        "hardware_autotune_summary",
        "hardware_autotune_signature",
        "hardware_autotune_at",
    ):
        if noisy in cleaned:
            cleaned[noisy] = ""
    return cleaned


def load_default_settings(target_platform: str = "macos") -> dict:
    import sys

    sys.path.insert(0, str(ROOT))
    from app.config import fresh_install_settings

    settings = scrub_settings(fresh_install_settings())
    if target_platform == "windows":
        settings["update_manifest_url"] = (
            "https://github.com/shiori2381jxh/"
            "novel_video_pipeline_mac_1.0.19-mac-update_20260709/"
            "releases/latest/download/latest-windows.json"
        )
    return settings


def load_default_profile() -> tuple[str, dict]:
    import sys

    sys.path.insert(0, str(ROOT))
    from app.config import DEFAULT_JAPANESE_PROFILE_NAME, builtin_profile_settings

    profile = builtin_profile_settings(DEFAULT_JAPANESE_PROFILE_NAME)
    if not profile:
        raise RuntimeError("Missing built-in Japanese tweet source profile: 異世界推文1")
    return DEFAULT_JAPANESE_PROFILE_NAME, scrub_settings(profile)


def copy_source(staging: Path, target_platform: str) -> None:
    for rel in COMMON_COPY_FILES + PLATFORM_COPY_FILES[target_platform]:
        src = ROOT / rel
        if src.exists():
            copy_file(src, staging / rel)
    for rel in COPY_DIRS:
        copy_directory(ROOT / rel, staging / rel)


def copy_sanitized_data(staging: Path, target_platform: str) -> None:
    """Create clean defaults from the designated recipe, never from live credentials."""
    settings = load_default_settings(target_platform)
    profile_name, profile = load_default_profile()

    settings_dst = staging / "data" / "settings.json"
    settings_dst.parent.mkdir(parents=True, exist_ok=True)
    settings_dst.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")

    defaults_dir = staging / "data" / "defaults"
    defaults_dir.mkdir(parents=True, exist_ok=True)
    (defaults_dir / "settings.template.json").write_text(
        json.dumps(load_default_settings(target_platform), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    profiles_dst = staging / "data" / "profiles"
    profiles_dst.mkdir(parents=True, exist_ok=True)
    default_profile = json.dumps(profile, ensure_ascii=False, indent=2)
    (profiles_dst / f"{profile_name}.json").write_text(default_profile, encoding="utf-8")
    (defaults_dir / f"{profile_name}.json").write_text(default_profile, encoding="utf-8")
    (defaults_dir / "profile.template.json").write_text(default_profile, encoding="utf-8")

    for rel in ("data/jobs", "data/projects", "data/runtime", "data/chrome_debug_profiles", "data/updates"):
        (staging / rel).mkdir(parents=True, exist_ok=True)


def chmod_commands(staging: Path) -> None:
    for rel in (
        "Open_GUI.command",
        "Install_Mac_Dependencies.command",
        "Install_VoxCPM.command",
        "scripts/start_gui_macos.command",
        "scripts/start_chrome_debug_macos.command",
        "scripts/start_seedance_canvas_macos.command",
    ):
        path = staging / rel
        if path.exists():
            path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def make_zip(staging: Path, zip_path: Path) -> str:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for src in sorted(staging.rglob("*")):
            if src.is_file():
                zf.write(src, src.relative_to(staging.parent))
    h = hashlib.sha256()
    with zip_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build_asset_url(repo: str, tag: str, zip_name: str, explicit: str = "") -> str:
    if explicit:
        return explicit
    repo = str(repo or "").strip().strip("/")
    if not repo:
        return ""
    return f"https://github.com/{repo}/releases/download/{tag}/{zip_name}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a scrubbed Windows or macOS release package.")
    parser.add_argument("--output-dir", default=str(DIST))
    parser.add_argument("--platform", choices=("macos", "windows", "all"), default="all")
    parser.add_argument("--repo", default="shiori2381jxh/novel_video_pipeline_mac_1.0.19-mac-update_20260709", help="GitHub release repo owner/name")
    parser.add_argument("--asset-url", default="", help="Explicit package download URL")
    parser.add_argument("--notes", default="", help="Release notes for latest.json")
    parser.add_argument("--notes-file", default="", help="Release notes file")
    args = parser.parse_args()

    platforms = ("macos", "windows") if args.platform == "all" else (args.platform,)
    for target_platform in platforms:
        build_platform_release(args, target_platform)
    return 0


def build_platform_release(args: argparse.Namespace, target_platform: str) -> tuple[Path, Path, str]:
    """Build one platform payload from the current shared source tree."""
    ver = version()
    tag = f"v{ver}"
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    platform_slug = "windows" if target_platform == "windows" else "mac"
    package_name = f"novel_video_pipeline_{platform_slug}_{safe_slug(ver)}_{time.strftime('%Y%m%d')}"
    staging = output_dir / package_name
    zip_path = output_dir / f"{package_name}.zip"
    manifest_name = "latest-windows.json" if target_platform == "windows" else "latest.json"
    latest_path = output_dir / manifest_name

    if staging.exists():
        shutil.rmtree(staging)
    if zip_path.exists():
        zip_path.unlink()
    staging.mkdir(parents=True)

    copy_source(staging, target_platform)
    copy_sanitized_data(staging, target_platform)
    if target_platform == "macos":
        chmod_commands(staging)
    package_manifest = create_update_manifest(
        staging,
        version=ver,
        platform=target_platform,
        source_commit=source_commit(),
    )
    (staging / MANIFEST_NAME).write_text(
        json.dumps(package_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    digest = make_zip(staging, zip_path)
    verify_archive_manifest(zip_path, target_platform)

    notes = args.notes
    if args.notes_file:
        notes_file = Path(args.notes_file)
        if notes_file.exists():
            notes = notes_file.read_text(encoding="utf-8")
    if not notes:
        platform_name = "Windows" if target_platform == "windows" else "macOS"
        notes = f"Novel Video Pipeline {ver} {platform_name} update."

    manifest = {
        "version": ver,
        "url": build_asset_url(args.repo, tag, zip_path.name, args.asset_url),
        "sha256": digest,
        "notes": notes.strip(),
        "mandatory": False,
        "platform": target_platform,
        "source_version": ver,
        "source_commit": source_commit(),
        "gui_sha256": file_sha256(ROOT / "app" / "gui.py"),
    }
    latest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(zip_path)
    print(latest_path)
    print(digest)
    return zip_path, latest_path, digest


if __name__ == "__main__":
    raise SystemExit(main())
