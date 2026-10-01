# YouTube Title A/B Test Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a Windows scheduled-publish A/B title toggle that safely prepares and submits exactly three Studio title candidates.

**Architecture:** Persist one profile-scoped boolean from the scheduling dialog. Keep title rules in `pipeline_runner`, where templates, prefixes, tags, and limits already live; pass only processed strings through `app.upload` to Studio automation.

**Tech Stack:** Python 3, Tkinter, Playwright sync API, pytest.

## Global Constraints

- The GUI text is `开启 A/B 测试`; enabled confirmation includes `标题 A/B 测试：开启（提交 3 个候选标题）`.
- Save using `config.set("youtube_ab_test_enabled", ab_test_enabled)`, `config.save_profile(selected_configuration_name)`, then `config.save()`.
- Use exactly `metadata["titles"][:3]`; apply the existing template, prefix, tags, and `youtube_title_max_chars` logic individually.
- Fewer than three source candidates, empty processed titles, or duplicate processed titles stop before browser upload.
- Disabled uploads retain the existing selected/random single-title path.
- Support every Chinese and English selector given in the specification.

---

### Task 1: Configuration and schedule-dialog state

**Files:** Modify `app/config.py:640-670`, `app/gui.py:5700-5760, 6030-6170, 6330-6380`; test `tests/test_pipeline_title_ab_test.py`.

**Interfaces:** Add `youtube_ab_test_enabled: bool` to `DEFAULT_SETTINGS`; extend `_ask_batch_schedule_datetimes(title, ids, mode)` with a final `ab_test_enabled: bool` result.

- [ ] **Step 1: Write failing tests**

```python
def test_default_settings_disable_youtube_title_ab_test():
    from app.config import DEFAULT_SETTINGS
    assert DEFAULT_SETTINGS["youtube_ab_test_enabled"] is False

def test_schedule_choice_carries_ab_test_enabled():
    assert make_schedule_choice({"ab_test_enabled": True})[-1] is True
```

- [ ] **Step 2: Verify RED** — `python -m pytest tests/test_pipeline_title_ab_test.py -q`; expect failure because the key/result is absent.

- [ ] **Step 3: Implement minimal GUI flow**

```python
ab_test_enabled_var = tk.BooleanVar(value=bool(selected_settings.get("youtube_ab_test_enabled", False)))
ttk.Checkbutton(controls, text="开启 A/B 测试", variable=ab_test_enabled_var).pack(side=tk.LEFT, padx=(18, 0))
result["ab_test_enabled"] = bool(ab_test_enabled_var.get())
config.set("youtube_ab_test_enabled", ab_test_enabled)
config.save_profile(selected_configuration_name)
config.save()
```

Add the confirmation line when true; unpack the value in `_schedule_selected_jobs_on_youtube`; do not alter script scheduling.

- [ ] **Step 4: Verify GREEN** — rerun the focused test; expect PASS.
- [ ] **Step 5: Commit** — `git add app/config.py app/gui.py tests/test_pipeline_title_ab_test.py && git commit -m "feat: add scheduled upload ab test toggle"`.

### Task 2: Prepare and validate three final titles

**Files:** Modify `app/pipeline_runner.py:6981-7020, 9190-9335`; test `tests/test_pipeline_title_ab_test.py`.

**Interfaces:** Produce `_prepare_upload_ab_test_titles(metadata, title_template, profile_context, title_limit, generated_tags, series_title, series_episode, episode_label, series_prefix) -> list[str]`; invalid data raises `RuntimeError` containing `A/B` before `upload_to_youtube` is called.

- [ ] **Step 1: Write failing tests**

```python
def test_ab_titles_apply_template_tags_and_length_limit():
    titles = pr._prepare_upload_ab_test_titles({"titles": ["一", "二", "三"], "generated_tags": "#标签"}, "标题 {candidate_title}", {}, 12, "#标签", "", "", "", "")
    assert len(titles) == 3
    assert all(len(value) <= 12 and value.startswith("标题 ") for value in titles)

def test_ab_titles_reject_fewer_than_three_candidates():
    with pytest.raises(RuntimeError, match="A/B.*3"):
        pr._prepare_upload_ab_test_titles({"titles": ["一", "二"]}, "{candidate_title}", {}, 100, "", "", "", "", "")

def test_ab_titles_reject_duplicates_after_processing():
    with pytest.raises(RuntimeError, match="重复"):
        pr._prepare_upload_ab_test_titles({"titles": ["一", "二", "三"]}, "固定", {}, 100, "", "", "", "", "")
```

- [ ] **Step 2: Verify RED** — `python -m pytest tests/test_pipeline_title_ab_test.py -q`; expect missing helper.

- [ ] **Step 3: Implement minimal shared title builder**

Extract the current template/prefix/tag/length sequence into a helper accepting one candidate. For enabled config, process `metadata["titles"][:3]`, validate three distinct nonempty results, make item one the normal `upload_title`, and pass all three:

```python
video_id = upload_to_youtube(video, upload_title, description=upload_description, visibility=visibility, cover_path=cover if cover and cover.exists() else None, flow=flow, upload_policy=upload_policy, ab_test_titles=ab_test_titles)
```

When disabled, retain `_persistent_upload_candidate` and the existing path unchanged.

- [ ] **Step 4: Verify GREEN** — rerun focused tests; expect PASS.
- [ ] **Step 5: Commit** — `git add app/pipeline_runner.py tests/test_pipeline_title_ab_test.py && git commit -m "feat: prepare youtube ab test titles"`.

### Task 3: Test Studio A/B controls

**Files:** Modify only if needed: `app/vendor/stage5_upload_browser.py:937-982, 1088-1122`; test `tests/test_stage5_upload_browser.py`.

**Interfaces:** `_configure_title_ab_test(page, titles, delays, on_log) -> None` accepts precisely three unique nonempty titles and raises `RuntimeError` on UI failure.

- [ ] **Step 1: Write failing fake-page tests**

```python
def test_configure_ab_test_clears_fills_and_submits_english_controls():
    page = FakePage.with_ab_controls(language="en")
    upload._configure_title_ab_test(page, ["A #x", "B #x", "C #x"], FakeDelays(), logs.append)
    assert page.ab_button.clicked and page.setup_button.clicked
    assert [box.text for box in page.title_boxes] == ["A #x", "B #x", "C #x"]

def test_configure_ab_test_rejects_duplicates_before_clicking():
    page = FakePage.with_ab_controls(language="zh")
    with pytest.raises(RuntimeError, match="互不相同"):
        upload._configure_title_ab_test(page, ["A", "A", "C"], FakeDelays(), lambda _: None)
    assert not page.ab_button.clicked
```

- [ ] **Step 2: Verify RED** — `python -m pytest tests/test_stage5_upload_browser.py -q`; expect a targeted failure if the current helper is incomplete.
- [ ] **Step 3: Make required browser-only corrections** — preserve exact Chinese/English selectors, clear every contenteditable before typing, then click setup after all inputs; log the specified start/success strings; empty list must not open A/B UI.
- [ ] **Step 4: Verify GREEN** — rerun test; expect PASS.
- [ ] **Step 5: Commit** — `git add app/vendor/stage5_upload_browser.py tests/test_stage5_upload_browser.py && git commit -m "test: cover youtube studio title ab test"`.

### Task 4: Pipeline forwarding and final validation

**Files:** Modify `tests/test_pipeline_title_ab_test.py`; production files only to fix discovered defects.

- [ ] **Step 1: Write a failing forwarding test**

```python
def test_enabled_ab_test_forwards_three_processed_titles(monkeypatch, tmp_path):
    forwarded = []
    monkeypatch.setattr(pr, "upload_to_youtube", lambda *_args, **kwargs: forwarded.append(kwargs["ab_test_titles"]) or "id")
    # Run the minimal completed-job fixture using metadata.json title candidates.
    assert forwarded and len(forwarded[0]) == 3
```

- [ ] **Step 2: Verify RED** — run only that test; expect missing/empty `ab_test_titles` before forwarding is implemented.
- [ ] **Step 3: Use the real metadata/profile fixture and make no behavior changes beyond Tasks 1-3.**
- [ ] **Step 4: Verify all required checks**

```bash
python -m pytest tests/test_pipeline_title_ab_test.py tests/test_stage5_upload_browser.py -q
python3 -m py_compile app/config.py app/gui.py app/pipeline_runner.py app/upload.py app/vendor/stage5_upload_browser.py app/youtube_ad_suitability.py app/updater.py app/update_tab.py scripts/apply_update.py scripts/build_release_package.py
python3 -m compileall app
python3 - <<'PY'
from app import upload
mod = upload._load()
print(mod.__name__, hasattr(mod, "upload_via_browser"), hasattr(mod, "_select_file_with_playwright"))
from app.config import config
print(config.get("settings_schema_version"), config.get("browser_chrome_profile"))
from app.utils.secrets import redact_secret_text
print(redact_secret_text("Bearer sk-example1234567890"))
PY
```

Expected: all commands exit 0, targeted tests pass, capability flags are true, and the secret is redacted.

- [ ] **Step 5: Commit and inspect** — `git add tests/test_pipeline_title_ab_test.py && git commit -m "test: verify ab title upload forwarding"`; then inspect `git status --short` and the scoped diff.
