"""Platform actions performed only after a verified update transaction."""
from __future__ import annotations

import base64
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Sequence


def current_platform() -> str:
    return "windows" if os.name == "nt" else "macos"


def ensure_windows_desktop_shortcut(
    app_root: Path,
    desktop: Path | None = None,
    *,
    runner: Callable[[Sequence[str]], object] | None = None,
) -> Path:
    desktop = desktop or Path.home() / "Desktop"
    desktop.mkdir(parents=True, exist_ok=True)
    shortcut = desktop / "Novel Video Pipeline.lnk"
    launcher = app_root / "启动.bat"
    if not launcher.is_file():
        raise RuntimeError(f"Windows launcher is missing: {launcher}")
    command_shell = Path(os.environ.get("COMSPEC") or r"C:\Windows\System32\cmd.exe")

    if runner is None:
        # WScript.Shell.Save can use the legacy system code page for the
        # shortcut's own path. Write it in the system temporary directory,
        # then let Python copy it to a Unicode desktop path.
        with tempfile.TemporaryDirectory(prefix="novel-shortcut-") as temporary:
            staged_shortcut = ensure_windows_desktop_shortcut(
                app_root, Path(temporary), runner=lambda command: subprocess.run(command, check=True)
            )
            staged_destination = desktop / f".{shortcut.name}.{os.getpid()}.tmp"
            try:
                shutil.copyfile(staged_shortcut, staged_destination)
                os.replace(staged_destination, shortcut)
            finally:
                staged_destination.unlink(missing_ok=True)
        return shortcut

    def powershell_literal(path: Path) -> str:
        return str(path).replace("'", "''")

    script = (
        "$ErrorActionPreference = 'Stop'; "
        "$shell = New-Object -ComObject WScript.Shell; "
        f"$link = $shell.CreateShortcut('{powershell_literal(shortcut)}'); "
        f"$link.TargetPath = '{powershell_literal(command_shell)}'; "
        f"$link.Arguments = '{powershell_literal(f'/d /c ""{launcher}""')}'; "
        f"$link.WorkingDirectory = '{powershell_literal(app_root)}'; $link.Save()"
    )
    encoded_script = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    command = ["powershell", "-NoProfile", "-EncodedCommand", encoded_script]
    runner(command)
    return shortcut


def is_executable(path: Path) -> bool:
    return bool(path.stat().st_mode & 0o111)


def verify_platform_entrypoint(app_root: Path, platform: str | None = None) -> None:
    """Confirm the platform launcher survived the update before reporting success."""
    platform = platform or current_platform()
    if platform == "windows":
        launcher = app_root / "启动.bat"
        if not launcher.is_file():
            raise RuntimeError(f"Windows launcher is missing: {launcher}")
        return
    if platform == "macos":
        launcher = app_root / "Open_GUI.command"
        if not launcher.is_file():
            raise RuntimeError(f"macOS launcher is missing: {launcher}")
        if not is_executable(launcher):
            raise RuntimeError(f"macOS launcher is not executable: {launcher}")
        return
    raise RuntimeError(f"Unsupported update platform: {platform}")
