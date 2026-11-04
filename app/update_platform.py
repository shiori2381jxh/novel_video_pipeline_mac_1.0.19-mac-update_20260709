"""Platform actions performed only after a verified update transaction."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable


def current_platform() -> str:
    import os

    return "windows" if os.name == "nt" else "macos"


def ensure_windows_desktop_shortcut(
    app_root: Path, desktop: Path | None = None, *, runner: Callable[[str], object] | None = None
) -> Path:
    desktop = desktop or Path.home() / "Desktop"
    shortcut = desktop / "Novel Video Pipeline.lnk"
    launcher = app_root / "启动.bat"
    if not launcher.is_file():
        raise RuntimeError(f"Windows launcher is missing: {launcher}")
    script = (
        "$ErrorActionPreference = 'Stop'; "
        "$shell = New-Object -ComObject WScript.Shell; "
        f"$link = $shell.CreateShortcut('{shortcut}'); "
        f"$link.TargetPath = '{launcher}'; "
        f"$link.WorkingDirectory = '{app_root}'; $link.Save()"
    )
    if runner is not None:
        runner(script)
    else:
        subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True)
    return shortcut
