# Windows Unicode Launcher Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make double-clicking `启动.bat` start the GUI from project paths containing Chinese, Japanese, and spaces.

**Architecture:** `启动.bat` remains the entry point but calls a PowerShell launcher. The launcher uses its own script directory to derive the project root, validates the virtual-environment Python executable, and runs `python -m app.gui` without a second `cmd.exe` path expansion.

**Tech Stack:** Windows batch, Windows PowerShell 5.1+, Python 3.12, pytest.

## Global Constraints

- Keep `启动.bat` as the normal operator entry point.
- Do not change settings, job state, profiles, or queue behavior.
- Preserve `scripts/start_gui_windows.bat` for manual compatibility paths.
- Append GUI stdout and stderr to `data/runtime/gui_launch.log`.

---

### Task 1: Add a regression test and Unicode-safe launcher

**Files:**
- Create: `tests/test_windows_unicode_launcher.py`
- Modify: `启动.bat`
- Create: `scripts/start_gui_windows.ps1`

**Interfaces:**
- Consumes: repository-root `启动.bat`.
- Produces: a batch file naming `scripts/start_gui_windows.ps1`, plus a launcher whose project-root resolution begins with `$PSScriptRoot`.

- [ ] **Step 1: Write the failing test**

```python
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def test_windows_entrypoint_delegates_to_unicode_safe_powershell_launcher():
    entrypoint = (ROOT / "启动.bat").read_text(encoding="utf-8")
    launcher = ROOT / "scripts" / "start_gui_windows.ps1"
    assert "start_gui_windows.ps1" in entrypoint
    assert "powershell.exe" in entrypoint.lower()
    assert launcher.exists()
    assert "$PSScriptRoot" in launcher.read_text(encoding="utf-8")
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest tests/test_windows_unicode_launcher.py -v`

Expected: FAIL because no PowerShell launcher exists.

- [ ] **Step 3: Implement the minimal launch chain**

Replace `启动.bat` with a delegation to `powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start_gui_windows.ps1" %*`.

Create `scripts/start_gui_windows.ps1` with this implementation:

```powershell
$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$runtimeDir = Join-Path $projectRoot 'data\runtime'
$log = Join-Path $runtimeDir 'gui_launch.log'
New-Item -ItemType Directory -Force -Path $runtimeDir | Out-Null
if (-not (Test-Path -LiteralPath $python)) { throw "Python environment missing: $python" }
Push-Location -LiteralPath $projectRoot
try { & $python -m app.gui @args *>> $log; exit $LASTEXITCODE } finally { Pop-Location }
```

- [ ] **Step 4: Run the targeted test**

Run: `python -m pytest tests/test_windows_unicode_launcher.py -v`

Expected: PASS.

- [ ] **Step 5: Commit the task**

Run: `git add -- 启动.bat scripts/start_gui_windows.ps1 tests/test_windows_unicode_launcher.py && git commit -m "fix: launch GUI from Unicode Windows paths"`

### Task 2: Validate syntax and runtime dependencies

**Files:**
- Validate: `启动.bat`, `scripts/start_gui_windows.ps1`
- Validate: files in the `AGENTS.md` safe validation bundle.

**Interfaces:**
- Consumes: the Task 1 launcher.
- Produces: evidence that batch delegation, PowerShell parsing, and Python runtime imports succeed.

- [ ] **Step 1: Parse the PowerShell file**

Run the PowerShell parser against `scripts/start_gui_windows.ps1`; exit with an error when its parser error collection is nonempty.

- [ ] **Step 2: Verify the batch delegation**

Run: `findstr /I /C:"start_gui_windows.ps1" 启动.bat`

Expected: one matching line.

- [ ] **Step 3: Run the documented safe validation bundle**

Run the compilation, import, configuration, and secret-redaction commands from `AGENTS.md`.

Expected: all commands exit successfully.

- [ ] **Step 4: Commit any remaining validated changes**

Run: `git status --short`

Expected: no uncommitted launcher or test changes.
