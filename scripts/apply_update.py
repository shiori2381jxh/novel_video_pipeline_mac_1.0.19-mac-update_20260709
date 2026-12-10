#!/usr/bin/env python3
"""Apply a downloaded update zip while preserving local user data."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import sys
import time
import traceback
import zipfile
from pathlib import Path

# Also support the historical direct-script entry point used by older installs.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.update_platform import ensure_windows_desktop_shortcut, verify_platform_entrypoint


COPY_DIRS = ("app", "assets", "docs", "scripts", "prompts", "vendor", "TTS试听")
COPY_FILES = (
    "AGENTS.md",
    "README.md",
    "Open_GUI.command",
    "Install_Mac_Dependencies.command",
    "Install_VoxCPM.command",
    "Install_Windows_Dependencies.bat",
    "Install_VoxCPM.bat",
    "Chrome调试模式启动.bat",
    "Seedance画布.bat",
    "启动.bat",
    "桌面GUI.bat",
    "requirements.txt",
    "update.bat",
)
PROTECTED_DATA_ITEMS = (
    "settings.json",
    "profiles",
    "jobs",
    "projects",
    "runtime",
    "chrome_debug_profile",
    "chrome_debug_profiles",
    "updates",
)


def log(handle, message: str) -> None:
    text = str(message)
    print(text, flush=True)
    handle.write(text + "\n")
    handle.flush()


def safe_extract(zip_path: Path, target: Path) -> None:
    root = target.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            dest = (target / member.filename).resolve()
            if root != dest and root not in dest.parents:
                raise RuntimeError(f"Unsafe path in update zip: {member.filename}")
        zf.extractall(target)


def find_payload_root(extract_dir: Path) -> Path:
    if (extract_dir / "app" / "gui.py").exists():
        return extract_dir
    children = [p for p in extract_dir.iterdir() if p.is_dir()]
    for child in children:
        if (child / "app" / "gui.py").exists():
            return child
    raise RuntimeError("Update package does not contain app/gui.py")


def current_platform() -> str:
    return "windows" if os.name == "nt" else "macos"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_and_validate_payload(extract_dir: Path) -> tuple[Path, dict]:
    payload = find_payload_root(extract_dir)
    manifest_path = payload / "update-manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError("Update package is missing update-manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("platform") != current_platform():
        raise RuntimeError("Update package platform does not match this computer")
    managed = manifest.get("managed") or {}
    for relative in manifest.get("required_entrypoints") or ():
        if relative not in managed or not (payload / relative).is_file():
            raise RuntimeError(f"Update package is missing required file: {relative}")
    for relative, expected in managed.items():
        path = payload / relative
        if not path.is_file() or file_sha256(path) != expected:
            raise RuntimeError(f"Update package digest mismatch: {relative}")
    return payload, manifest


def replace_path(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.replace(src, dst)


def write_journal(path: Path, *, status: str, entries: list[dict]) -> None:
    """Atomically persist enough state to restore a process interrupted mid-update."""
    data = {"schema_version": 1, "status": status, "entries": entries}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def remove_file(path: Path) -> None:
    if path.is_file() or path.is_symlink():
        path.unlink()
    elif path.exists():
        raise RuntimeError(f"Transaction expected a file but found a directory: {path}")


def rollback_transaction(target: Path, transaction: Path, entries: list[dict]) -> None:
    """Restore the pre-update file set from a durable transaction journal."""
    for entry in reversed(entries):
        relative = entry["relative"]
        dst = target / relative
        original = transaction / "rollback" / relative
        staged = transaction / "staged" / relative
        if original.is_file():
            remove_file(dst)
            replace_path(original, dst)
        elif not entry.get("had_original", False) and not staged.exists():
            # The staged file was already moved into place, so remove the file
            # that did not exist before the interrupted transaction.
            remove_file(dst)
    write_journal(transaction / "journal.json", status="rollback_complete", entries=entries)


def recover_interrupted_transactions(target: Path, handle=None) -> None:
    """Recover any prior transaction that stopped before it reached completion."""
    updates_dir = target / "data" / "updates"
    if not updates_dir.is_dir():
        return
    for transaction in sorted(updates_dir.glob("transaction_*")):
        journal_path = transaction / "journal.json"
        if not journal_path.is_file():
            continue
        try:
            journal = json.loads(journal_path.read_text(encoding="utf-8"))
            status = journal.get("status")
            entries = journal.get("entries")
            if status != "in_progress" or not isinstance(entries, list):
                continue
            rollback_transaction(target, transaction, entries)
            if handle is not None:
                log(handle, f"Recovered interrupted transaction: {transaction.name}")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RuntimeError(f"Could not recover interrupted update transaction: {transaction}") from exc


def is_protected_relative_path(relative: str) -> bool:
    parts = Path(relative).parts
    return len(parts) > 1 and parts[0] == "data" and parts[1] in PROTECTED_DATA_ITEMS


def copy_tree(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".DS_Store"))


def merge_tree(src: Path, dst: Path) -> None:
    """Merge bundled samples without deleting auditions generated by the user."""
    shutil.copytree(
        src,
        dst,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".DS_Store"),
    )


def copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def backup_user_config(target: Path, backup_dir: Path, handle) -> None:
    data_dir = target / "data"
    backup_dir.mkdir(parents=True, exist_ok=True)
    for name in ("settings.json", "profiles"):
        src = data_dir / name
        if not src.exists():
            continue
        dst = backup_dir / name
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            copy_file(src, dst)
        log(handle, f"Backed up data/{name} -> {dst}")


def copy_data_defaults(payload: Path, target: Path, handle) -> None:
    src = payload / "data" / "defaults"
    if not src.exists():
        return
    dst = target / "data" / "defaults"
    copy_tree(src, dst)
    log(handle, "Updated data/defaults templates")


def chmod_commands(target: Path) -> None:
    candidates = [
        target / "Open_GUI.command",
        target / "Install_Mac_Dependencies.command",
        target / "Install_VoxCPM.command",
        target / "scripts" / "start_gui_macos.command",
        target / "scripts" / "start_chrome_debug_macos.command",
        target / "scripts" / "start_seedance_canvas_macos.command",
    ]
    for path in candidates:
        if path.exists():
            path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def write_update_marker(target: Path, version: str, backup_dir: Path) -> None:
    marker = target / "data" / "updates" / "last_update.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(
        json.dumps(
            {
                "version": version,
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "backup_dir": str(backup_dir),
                "protected": [f"data/{name}" for name in PROTECTED_DATA_ITEMS],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def apply_update(zip_path: Path, target: Path, version: str, wait: float, *, state: dict | None = None) -> Path:
    state = state if state is not None else {}
    if wait > 0:
        time.sleep(wait)
    zip_path = zip_path.resolve()
    target = target.resolve()
    shortcut_target = target
    if os.name == "nt":
        # Use Win32 extended paths for deep installation / transaction trees.
        def extended(path: Path) -> Path:
            value = str(path)
            if value.startswith("\\\\?\\"):
                return path
            if value.startswith("\\\\"):
                return Path("\\\\?\\UNC\\" + value[2:])
            return Path("\\\\?\\" + value)
        zip_path, target = extended(zip_path), extended(target)
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    updates_dir = target / "data" / "updates"
    extract_dir = updates_dir / f"apply_extract_{version}_{timestamp}"
    log_path = updates_dir / f"apply_update_{version}_{timestamp}.log"
    state.update(phase="prepare", log_path=str(log_path))
    updates_dir.mkdir(parents=True, exist_ok=True)

    with log_path.open("a", encoding="utf-8") as handle:
        log(handle, f"Applying update {version}")
        log(handle, f"Zip: {zip_path}")
        log(handle, f"Target: {target}")
        state["phase"] = "recover"
        recover_interrupted_transactions(target, handle)
        if not (target / "app" / "gui.py").exists():
            raise RuntimeError(f"Target does not look like the app root: {target}")
        if extract_dir.exists():
            shutil.rmtree(extract_dir)
        extract_dir.mkdir(parents=True, exist_ok=True)
        state["phase"] = "extract_and_validate"
        safe_extract(zip_path, extract_dir)
        payload, manifest = load_and_validate_payload(extract_dir)
        log(handle, f"Payload: {payload}")
        transaction = updates_dir / f"transaction_{version}_{timestamp}"
        staged = transaction / "staged"
        rollback = transaction / "rollback"
        journal_path = transaction / "journal.json"
        journal: list[dict] = []
        venv_config = target / ".venv" / "pyvenv.cfg"
        venv_digest = file_sha256(venv_config) if venv_config.is_file() else ""
        write_journal(journal_path, status="in_progress", entries=journal)
        marker = updates_dir / "last_update.json"
        try:
            state["phase"] = "replace_files"
            for relative in manifest["managed"]:
                if is_protected_relative_path(relative):
                    continue
                src = payload / relative
                dst = target / relative
                staged_path = staged / relative
                copy_file(src, staged_path)
                old_path = rollback / relative
                entry = {"relative": relative, "had_original": dst.exists()}
                journal.append(entry)
                write_journal(journal_path, status="in_progress", entries=journal)
                if entry["had_original"]:
                    replace_path(dst, old_path)
                replace_path(staged_path, dst)
            state["phase"] = "verify_installation"
            for relative, expected in manifest["managed"].items():
                if is_protected_relative_path(relative):
                    continue
                if file_sha256(target / relative) != expected:
                    raise RuntimeError(f"Post-install digest mismatch: {relative}")
            if venv_digest and file_sha256(venv_config) != venv_digest:
                raise RuntimeError("Virtual environment configuration changed during update")
            chmod_commands(target)
            platform = current_platform()
            verify_platform_entrypoint(target, platform)
            if platform == "windows":
                ensure_windows_desktop_shortcut(shortcut_target)
            state["phase"] = "finalize"
            # Journal the marker as well: a crash between writing it and
            # committing the transaction must not advertise a rolled-back version.
            marker_relative = "data/updates/last_update.json"
            marker_existed = marker.is_file()
            if marker_existed:
                copy_file(marker, rollback / marker_relative)
            journal.append({"relative": marker_relative, "had_original": marker_existed})
            write_journal(journal_path, status="in_progress", entries=journal)
            write_update_marker(target, version, rollback)
            write_journal(journal_path, status="complete", entries=journal)
            log(handle, "Update complete. User data was preserved.")
        except Exception:
            rollback_transaction(target, transaction, journal)
            log(handle, "ROLLBACK COMPLETE")
            raise
    return log_path


def write_status(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def wait_for_parent(pid: int, cancel_file: Path | None, timeout: float = 600) -> None:
    """Wait for the actual GUI process, checking cancellation while it exits."""
    if not pid:
        return
    deadline = time.monotonic() + timeout
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x00100000, False, pid)
        if not handle:
            if ctypes.get_last_error() == 87:  # PID no longer exists
                return
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            while True:
                if cancel_file and cancel_file.exists():
                    raise RuntimeError("Update launch was cancelled")
                result = kernel.WaitForSingleObject(handle, 200)
                if result == 0:
                    return
                if result != 0x102:
                    raise ctypes.WinError(ctypes.get_last_error())
                if time.monotonic() >= deadline:
                    raise TimeoutError("Timed out waiting for GUI process to exit")
        finally:
            kernel.CloseHandle(handle)
    else:
        while True:
            if cancel_file and cancel_file.exists():
                raise RuntimeError("Update launch was cancelled")
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            if time.monotonic() >= deadline:
                raise TimeoutError("Timed out waiting for GUI process to exit")
            time.sleep(0.2)


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply Novel Video Pipeline update package.")
    parser.add_argument("--zip", required=True, help="Downloaded update zip path")
    parser.add_argument("--target", required=True, help="Existing app root to update")
    parser.add_argument("--version", default="", help="Update version")
    parser.add_argument("--wait", type=float, default=0, help="Optional additional delay")
    parser.add_argument("--parent-pid", type=int, default=0)
    parser.add_argument("--status-file")
    parser.add_argument("--cancel-file")
    args = parser.parse_args()
    version = args.version or "unknown"
    status_path = Path(args.status_file) if args.status_file else Path(args.target) / "data" / "updates" / f"apply_status_{version}_{time.strftime('%Y%m%d_%H%M%S')}_{os.getpid()}.json"
    cancel_file = Path(args.cancel_file) if args.cancel_file else None
    state = {"status": "started", "version": version, "pid": os.getpid(), "phase": "waiting_for_parent", "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        write_status(status_path, state)
        wait_for_parent(args.parent_pid, cancel_file)
        if cancel_file and cancel_file.exists():
            raise RuntimeError("Update launch was cancelled")
        log_path = apply_update(Path(args.zip), Path(args.target), version, args.wait, state=state)
        state.update(status="success", phase="complete", log_path=str(log_path), completed_at=time.strftime("%Y-%m-%d %H:%M:%S"))
        write_status(status_path, state)
    except Exception as exc:
        state.update(status="failure", error=str(exc), exception_type=type(exc).__name__, traceback=traceback.format_exc(), completed_at=time.strftime("%Y-%m-%d %H:%M:%S"))
        try:
            write_status(status_path, state)
        except Exception:
            traceback.print_exc()
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    print(f"Update log: {log_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
