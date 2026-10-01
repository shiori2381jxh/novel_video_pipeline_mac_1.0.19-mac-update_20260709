# Apply Profile and Failed-Task Recovery Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Apply live GUI settings to selected task snapshots and safely resume failed tasks.

**Architecture:** `pipeline_runner` owns snapshot writes, recovery dispatch, retry metadata, and logs. `gui` persists the live form then delegates to the pipeline operation. Tests use isolated temporary task directories and monkeypatched worker creation.

**Tech Stack:** Python, Tkinter, JSON, pytest.

## Global Constraints

- Never replace an active worker's snapshot.
- Never delete generated task files while applying a profile.
- Resume failed work with `start_worker(..., resume=True)`.
- A resume failure leaves stage `failed`, writes retry fields, and logs `需要重试：<reason>`.
- A successful immediate or queued submission clears retry fields.
- `/models` reachability is not image-generation permission verification.

---

### Task 1: Test and implement the pipeline recovery operation

**Files:**
- Modify: `app/pipeline_runner.py:1218-1266`
- Create: `tests/test_apply_profile_recovery.py`

**Interfaces:**
- Produces: `apply_current_settings_to_jobs(job_ids, profile_name, settings) -> dict` with `updated`, `resumed`, `queued`, and `retry_required` lists.

- [ ] Write a failing snapshot test that creates a queued task with `images/scene.png`, applies `{"ai_api_base_url": "https://new", "active_profile": "配置1"}`, then asserts the snapshot changed and the image remains.
- [ ] Write a failing failed-task test that monkeypatches `start_worker` to return `(job_id, 0)`, then asserts `resume=True`, a queued result, and cleared retry fields.
- [ ] Write a failing submission-error test that uses no input or raises from `start_worker`, then asserts stage remains `failed`, `retry_required` is true, the reason is stored, and `run.log` contains `需要重试：`.
- [ ] Run `python -m pytest tests/test_apply_profile_recovery.py -v`; expect missing-interface failures.
- [ ] Implement `apply_current_settings_to_jobs`: validate all jobs first, write non-secret live snapshots, preserve artifacts, resume only prior failures, and set/clear retry fields as specified.
- [ ] Preserve `apply_profile_to_jobs` as a compatibility wrapper that applies saved profiles only and does not resume jobs.
- [ ] Run `python -m pytest tests/test_apply_profile_recovery.py -v`; expect pass.
- [ ] Commit pipeline and tests with `feat: resume failed tasks after applying live settings`.

### Task 2: Persist the form and display manual-retry state

**Files:**
- Modify: `app/gui.py:2643-2659`
- Modify: `app/pipeline_runner.py:584-602`
- Modify: `tests/test_apply_profile_recovery.py`

**Interfaces:**
- Consumes: `_apply_config_form(save_profile=True)` and `apply_current_settings_to_jobs`.
- Produces: `stage_display(status) == "需要重试"` for marked failed statuses.

- [ ] Add failing `stage_display` tests for marked and unmarked failed statuses.
- [ ] Run `python -m pytest tests/test_apply_profile_recovery.py -k stage_display -v`; expect the marked-status assertion to fail.
- [ ] Update the GUI handler to save current controls into the active profile before passing `config.as_dict()` to the pipeline recovery operation.
- [ ] Refresh the task table and report updated, started/queued, and manual-retry counts.
- [ ] Update `stage_display` to return `需要重试` before its normal failed-stage mapping when `retry_required` is true.
- [ ] Run `python -m pytest tests/test_apply_profile_recovery.py -v`; expect pass.
- [ ] Commit GUI and tests with `feat: show tasks needing manual retry`.

### Task 3: Verify Windows safety bundle

**Files:**
- Modify: no files unless an existing operator document needs a concise behavior note.

- [ ] Run the AGENTS.md Python compile bundle with `python -m py_compile`.
- [ ] Run `python -m pytest -q`.
- [ ] Inspect `git diff --check` and the staged file list; exclude user settings, profiles, generated runtime data, and unrelated temporary directories.
- [ ] Commit only task-related code, tests, and documentation.
