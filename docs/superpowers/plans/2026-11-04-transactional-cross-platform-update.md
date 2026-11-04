# Transactional Cross-Platform Update Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make release packaging and online updates complete, transactional, recoverable, platform-specific, and compatible with Selectolax 1.x.

**Architecture:** The release builder creates a platform-labelled manifest of every managed file and required entrypoint, then verifies that manifest against the completed ZIP. The applier validates the archive before mutating the installation, swaps each managed item through a journalled staging/rollback transaction, and performs post-install verification before recording success. Platform helpers isolate Windows shortcut creation and macOS executable checks.

**Tech Stack:** Python 3.10+, `zipfile`, `hashlib`, `pathlib`, `pytest`, Windows PowerShell/COM shortcut creation, `selectolax>=1.0,<2` Lexbor backend.

## Global Constraints

- Windows and macOS packages must carry and enforce their own `platform` value.
- `.venv/`, `.venv/pyvenv.cfg`, and all protected `data/` items are never managed by the updater.
- The updater writes a success marker only after all post-install checks and platform actions complete.
- Any mutation failure rolls every previously swapped managed item back and logs the rollback outcome.
- Windows shortcut path is `%USERPROFILE%\\Desktop\\Novel Video Pipeline.lnk`; its target is the installed `启动.bat`.
- `requirements.txt` must declare `selectolax>=1.0,<2`; scraper imports must use `selectolax.lexbor`.

---

### Task 1: Define and verify the release manifest contract

**Files:**
- Modify: `scripts/build_release_package.py:15-280`
- Modify: `tests/test_release_package.py`
- Create: `tests/test_update_manifest.py`

**Interfaces:**
- Produces `build_release_package.create_update_manifest(staging: Path, version: str, platform: str, source_commit: str) -> dict`.
- Produces `build_release_package.verify_archive_manifest(zip_path: Path, expected_platform: str) -> dict`.
- Produces `update-manifest.json` at the package root with `schema_version`, `version`, `platform`, `source_commit`, `managed`, and `required_entrypoints`.
- Consumes the managed source lists already owned by `COMMON_COPY_FILES`, `PLATFORM_COPY_FILES`, and `COPY_DIRS`.

- [ ] **Step 1: Write failing release-manifest tests**

```python
def test_windows_release_manifest_lists_every_required_entrypoint(tmp_path, monkeypatch):
    source_root = make_release_source(tmp_path)
    monkeypatch.setattr(build_release_package, "ROOT", source_root)
    result = build_release_package.build_platform_release(args_for(tmp_path), "windows")
    zip_path, _, _ = result
    manifest = read_zip_json(zip_path, "update-manifest.json")

    assert manifest["platform"] == "windows"
    assert "app/gui.py" in manifest["required_entrypoints"]
    assert "启动.bat" in manifest["required_entrypoints"]
    assert manifest["managed"]["app/gui.py"] == sha256_from_zip(zip_path, "app/gui.py")


def test_release_build_fails_when_required_windows_launcher_is_missing(tmp_path, monkeypatch):
    source_root = make_release_source(tmp_path, omit="启动.bat")
    monkeypatch.setattr(build_release_package, "ROOT", source_root)

    with pytest.raises(RuntimeError, match="启动.bat"):
        build_release_package.build_platform_release(args_for(tmp_path), "windows")
```

- [ ] **Step 2: Run the manifest tests and confirm they fail because the manifest functions do not yet exist**

Run: `python -m pytest -q tests/test_release_package.py tests/test_update_manifest.py`

Expected: failure mentioning the missing manifest contract or a missing required-file check.

- [ ] **Step 3: Implement the manifest builder and archive re-verification**

```python
def create_update_manifest(staging: Path, version: str, platform: str, source_commit: str) -> dict:
    managed = {
        path.relative_to(staging).as_posix(): file_sha256(path)
        for path in sorted(staging.rglob("*")) if path.is_file()
    }
    required = required_entrypoints(platform)
    missing = [path for path in required if path not in managed]
    if missing:
        raise RuntimeError(f"Release is missing required files: {', '.join(missing)}")
    return {"schema_version": 1, "version": version, "platform": platform,
            "source_commit": source_commit, "managed": managed,
            "required_entrypoints": required}
```

Write `update-manifest.json` before zipping, then reopen the ZIP with `zipfile.ZipFile`, load that JSON, and compare every listed path/digest before producing `latest-windows.json` or `latest.json`.

- [ ] **Step 4: Run release-manifest tests and confirm they pass**

Run: `python -m pytest -q tests/test_release_package.py tests/test_update_manifest.py`

Expected: PASS with package-manifest and missing-entrypoint cases green.

- [ ] **Step 5: Commit the manifest contract**

```bash
git add scripts/build_release_package.py tests/test_release_package.py tests/test_update_manifest.py
git commit -m "feat: add verified platform release manifest"
```

### Task 2: Build a validate-before-mutate update transaction

**Files:**
- Modify: `scripts/apply_update.py:1-210`
- Create: `tests/test_apply_update.py`

**Interfaces:**
- Produces `load_and_validate_payload(zip_path: Path, extract_dir: Path, expected_platform: str) -> tuple[Path, dict]`.
- Produces `UpdateTransaction(target: Path, transaction_dir: Path)` with `stage_item`, `swap_item`, `rollback`, and `commit` methods.
- `apply_update()` returns only after the transaction commits; it raises on validation, replacement, or post-check failure.

- [ ] **Step 1: Write failing pre-mutation and rollback tests**

```python
def test_missing_manifest_entry_fails_without_changing_target(tmp_path):
    target = make_install(tmp_path)
    before = snapshot_managed_tree(target)
    archive = make_update_zip(tmp_path, omit="app/gui.py")

    with pytest.raises(RuntimeError, match="required"):
        apply_update.apply_update(archive, target, "1.2.0", wait=0)

    assert snapshot_managed_tree(target) == before


def test_failed_second_swap_restores_first_swapped_item(tmp_path, monkeypatch):
    target = make_install(tmp_path)
    archive = make_update_zip(tmp_path)
    original_gui = (target / "app/gui.py").read_bytes()
    monkeypatch.setattr(apply_update, "replace_path", fail_on_second_call())

    with pytest.raises(OSError):
        apply_update.apply_update(archive, target, "1.2.0", wait=0)

    assert (target / "app/gui.py").read_bytes() == original_gui
    assert "ROLLBACK COMPLETE" in latest_update_log(target).read_text(encoding="utf-8")
```

- [ ] **Step 2: Run the transaction tests and confirm they fail because validation and journalling are absent**

Run: `python -m pytest -q tests/test_apply_update.py -k "missing_manifest or second_swap"`

Expected: failure because current updates accept a package without a manifest and mutate directories in place.

- [ ] **Step 3: Implement validation and journalled replacement**

Create `load_and_validate_payload()` to safely extract the archive, find the payload root, load `update-manifest.json`, reject the wrong platform, verify every required entrypoint and digest, and return without changing `target`.

Create `UpdateTransaction` with a sibling transaction directory below `data/updates/`. For each managed relative path, copy the validated payload to `transaction_dir/staged/<relative path>`, move the old target item to `transaction_dir/rollback/<relative path>` with `os.replace`, then move the staged item to the target with `os.replace`. Append each completed move to `journal.json` before moving to the next item. `rollback()` iterates the journal in reverse and restores rollback items, then writes `ROLLBACK COMPLETE` or raises after writing `ROLLBACK FAILED`.

- [ ] **Step 4: Run all transaction tests and confirm they pass**

Run: `python -m pytest -q tests/test_apply_update.py`

Expected: PASS for validation-before-write, successful swaps, and injected rollback failure.

- [ ] **Step 5: Commit transactional application**

```bash
git add scripts/apply_update.py tests/test_apply_update.py
git commit -m "fix: apply updates through a rollback transaction"
```

### Task 3: Preserve local state and verify platform completion

**Files:**
- Modify: `scripts/apply_update.py:protected-path helpers and apply_update`
- Modify: `app/updater.py:extract_update and launch_update`
- Create: `app/update_platform.py`
- Modify: `tests/test_apply_update.py`
- Create: `tests/test_update_platform.py`

**Interfaces:**
- Produces `update_platform.current_platform() -> str` returning `windows` or `macos`.
- Produces `update_platform.ensure_windows_desktop_shortcut(app_root: Path, desktop: Path | None = None) -> Path`.
- Produces `verify_installed_payload(target: Path, manifest: dict, venv_digest: str | None) -> None`.
- `app.updater.extract_update()` rejects a ZIP whose manifest platform differs from `current_platform()`.

- [ ] **Step 1: Write failing preservation, platform, and shortcut tests**

```python
def test_update_preserves_pyvenv_and_protected_data(tmp_path):
    target = make_install(tmp_path, with_venv=True, with_user_data=True)
    pyvenv_before = (target / ".venv/pyvenv.cfg").read_bytes()
    settings_before = (target / "data/settings.json").read_bytes()

    apply_update.apply_update(make_update_zip(tmp_path), target, "1.2.0", wait=0)

    assert (target / ".venv/pyvenv.cfg").read_bytes() == pyvenv_before
    assert (target / "data/settings.json").read_bytes() == settings_before


def test_windows_shortcut_targets_installed_launcher(tmp_path):
    app_root = make_install(tmp_path)
    shortcut = update_platform.ensure_windows_desktop_shortcut(app_root, tmp_path / "Desktop")

    assert shortcut.name == "Novel Video Pipeline.lnk"
    assert shortcut_target(shortcut) == str(app_root / "启动.bat")


def test_windows_applier_rejects_macos_manifest_before_writes(tmp_path):
    target = make_install(tmp_path)
    with pytest.raises(RuntimeError, match="platform"):
        apply_update.apply_update(make_update_zip(tmp_path, platform="macos"), target, "1.2.0", wait=0)
```

- [ ] **Step 2: Run the platform tests and confirm they fail because no platform helper or virtual-environment fingerprint exists**

Run: `python -m pytest -q tests/test_apply_update.py tests/test_update_platform.py -k "pyvenv or shortcut or platform"`

Expected: failure for missing `update_platform` helpers and missing platform/venv checks.

- [ ] **Step 3: Implement platform and post-install verification**

Implement `current_platform()` from `sys.platform`; make both client and applier compare it to `manifest["platform"]`. Capture `.venv/pyvenv.cfg` SHA-256 before the transaction and require the identical digest after it. Exclude `.venv` and all `PROTECTED_DATA_ITEMS` from the manifest-managed set. Verify each installed managed digest plus each required entrypoint before committing.

Implement `ensure_windows_desktop_shortcut()` through PowerShell `WScript.Shell.CreateShortcut`, with arguments empty, working directory set to the app root, and target set to `启动.bat`. Keep COM/PowerShell invocation behind an injectable runner so tests use a fake shortcut writer. On macOS, verify `Open_GUI.command` exists and has execute permission. Treat either platform action failure as a transaction failure and rollback.

- [ ] **Step 4: Run preservation and platform tests and confirm they pass**

Run: `python -m pytest -q tests/test_apply_update.py tests/test_update_platform.py`

Expected: PASS, including unchanged virtual-environment data, wrong-platform rejection, and shortcut target assertion.

- [ ] **Step 5: Commit platform completion checks**

```bash
git add scripts/apply_update.py app/updater.py app/update_platform.py tests/test_apply_update.py tests/test_update_platform.py
git commit -m "feat: verify platform updates and restore Windows shortcut"
```

### Task 4: Migrate HTML scrapers to Selectolax Lexbor

**Files:**
- Modify: `requirements.txt`
- Modify: `app/scrapers/legado.py`
- Modify: `app/scrapers/kakuyomu.py`
- Modify: `app/scrapers/qingtian.py`
- Modify: `app/scrapers/syosetu.py`
- Create: `tests/test_selectolax_lexbor.py`

**Interfaces:**
- Uses `from selectolax.lexbor import LexborHTMLParser` in each parser module.
- Uses `from selectolax.lexbor import LexborNode` where node annotation is required.
- Keeps existing scraper public functions and return values unchanged.

- [ ] **Step 1: Write a failing Lexbor import and extraction test**

```python
def test_scrapers_use_lexbor_parser_for_css_extraction():
    from selectolax.lexbor import LexborHTMLParser
    from app.scrapers import kakuyomu, legado, qingtian, syosetu

    parser = LexborHTMLParser("<article><p>本文</p></article>")
    assert parser.css_first("article p").text() == "本文"
    assert kakuyomu.HTMLParser is LexborHTMLParser
    assert legado.HTMLParser is LexborHTMLParser
    assert qingtian.HTMLParser is LexborHTMLParser
    assert syosetu.HTMLParser is LexborHTMLParser
```

- [ ] **Step 2: Run the Lexbor test and confirm it fails because the scraper modules import `selectolax.parser`**

Run: `python -m pytest -q tests/test_selectolax_lexbor.py`

Expected: import failure or identity assertion failure under Selectolax 1.x.

- [ ] **Step 3: Update dependency and scraper imports**

Change `requirements.txt` to `selectolax>=1.0,<2`. Replace each `selectolax.parser` import with `selectolax.lexbor`, importing `LexborHTMLParser as HTMLParser` and `LexborNode as Node` when the module needs a `Node` type. Do not alter scraper selectors or extraction logic in this task.

- [ ] **Step 4: Run Lexbor scraper regression tests and confirm they pass**

Run: `python -m pytest -q tests/test_selectolax_lexbor.py`

Expected: PASS with Selectolax 1.x Lexbor imports and the representative CSS extraction behavior.

- [ ] **Step 5: Commit the dependency migration**

```bash
git add requirements.txt app/scrapers/legado.py app/scrapers/kakuyomu.py app/scrapers/qingtian.py app/scrapers/syosetu.py tests/test_selectolax_lexbor.py
git commit -m "fix: migrate scrapers to selectolax lexbor"
```

### Task 5: Verify archives through a clean-install update simulation

**Files:**
- Create: `tests/test_release_update_integration.py`
- Modify: `scripts/build_release_package.py:build_platform_release`
- Modify: `docs/online_update_github.md`

**Interfaces:**
- Produces `verify_release_install(zip_path: Path, platform: str, work_dir: Path) -> None` for test use.
- Consumes the generated `update-manifest.json` and `scripts.apply_update.apply_update()`.

- [ ] **Step 1: Write the failing clean-install test**

```python
def test_windows_release_updates_clean_install_with_complete_entrypoints(tmp_path, monkeypatch):
    source_root = make_release_source(tmp_path)
    monkeypatch.setattr(build_release_package, "ROOT", source_root)
    zip_path, _, _ = build_release_package.build_platform_release(args_for(tmp_path), "windows")
    installed = make_install(tmp_path / "installed", with_venv=True, with_user_data=True)

    apply_update.apply_update(zip_path, installed, "1.2.0", wait=0)

    assert (installed / "app/gui.py").is_file()
    assert (installed / "启动.bat").is_file()
    assert (installed / "scripts/apply_update.py").is_file()
    assert (installed / ".venv/pyvenv.cfg").is_file()
    assert no_success_marker_exists_after_failed_transaction(installed) is False
```

- [ ] **Step 2: Run the clean-install test and confirm it fails until Tasks 1–3 are in place**

Run: `python -m pytest -q tests/test_release_update_integration.py`

Expected: failure before manifest validation and transaction integration are complete.

- [ ] **Step 3: Implement the smallest release-validation helper required by the test**

Use the same archive produced by `build_platform_release`; do not duplicate packaging rules in the test. Ensure the test asserts platform entrypoints, manifest digest validation, preserved `.venv/pyvenv.cfg`, preserved user data, and an update marker written only after completion.

- [ ] **Step 4: Run the complete update and release suite**

Run: `python -m pytest -q tests/test_release_package.py tests/test_update_manifest.py tests/test_apply_update.py tests/test_update_platform.py tests/test_release_update_integration.py tests/test_selectolax_lexbor.py`

Expected: PASS with no package, rollback, platform, shortcut, or Lexbor failures.

- [ ] **Step 5: Update the release operator guide and commit the integration gate**

Document that each release must build both platform ZIPs, retain separate platform manifests, and pass the clean-install update suite before `scripts/publish_github_release.sh` uploads assets.

```bash
git add tests/test_release_update_integration.py scripts/build_release_package.py docs/online_update_github.md
git commit -m "test: validate release updates from a clean install"
```
