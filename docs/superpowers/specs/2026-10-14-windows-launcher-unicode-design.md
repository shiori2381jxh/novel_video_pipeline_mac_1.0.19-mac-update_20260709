# Windows Unicode launcher design

## Goal

Open the desktop GUI reliably when the project path contains Chinese, Japanese, or spaces.

## Cause

The batch-file chain expands a Unicode project path through `cmd.exe`.  On this machine the active legacy code page corrupts that path before the GUI command is executed.

## Design

Keep `启动.bat` as the double-click entry point, but make it invoke a small PowerShell launcher.  The PowerShell launcher resolves its own directory with Unicode-safe .NET path APIs, validates the virtual-environment interpreter, then starts `python -m app.gui` with the project root as its working directory.  It appends Python output to `data/runtime/gui_launch.log` and returns the GUI process exit code.

The existing `scripts/start_gui_windows.bat` remains available for compatibility, but `启动.bat` no longer uses it.  No queue, job state, or user settings are changed.

## Error handling

If the virtual environment interpreter is missing, the launcher writes an explicit message directing the operator to `Install_Windows_Dependencies.bat`.  GUI startup errors remain in the runtime log.

## Verification

Add a source-level test that asserts the batch entry point delegates to the PowerShell launcher and that the launcher uses a literal Unicode-safe project-root resolution path.  First run the test against the existing launcher to confirm failure, then implement the files and rerun the targeted test, Python compilation, and the project validation bundle.
