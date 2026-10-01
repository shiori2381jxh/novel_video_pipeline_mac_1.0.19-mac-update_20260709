# OpenAI Token Parameter Compatibility Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Allow OpenAI-compatible relays that reject `max_tokens` to retry once with `max_completion_tokens`, while preserving useful, redacted HTTP error details.

**Architecture:** Keep the compatibility decision entirely inside `LLMBackend._openai_compat_complete`. The initial request remains unchanged; only an HTTP 400 whose response body identifies both parameter names triggers a single rebuilt payload and retry. All final HTTP errors include the redacted provider response body.

**Tech Stack:** Python, httpx, pytest, project `http_post` wrapper.

## Global Constraints

- Keep the first OpenAI-compatible request payload using `max_tokens`.
- Retry exactly once only for HTTP 400 whose body includes both `max_tokens` and `max_completion_tokens`.
- Do not alter the Claude request path.
- Preserve secret redaction in all raised errors.
- A title/marketing failure must remain non-fatal to video composition but must not be uploaded as a fallback title.

---

### Task 1: Token-parameter compatibility and diagnostics

**Files:**
- Modify: `app/backends/llm.py:50-83`
- Create: `tests/test_llm_backend.py`

**Interfaces:**
- Consumes: `http_post(url, json, headers, timeout)` returning an httpx-like response.
- Produces: `LLMBackend.complete(system_prompt, user_text)` returning assistant content, or a `RuntimeError` with a redacted provider error body.

- [ ] **Step 1: Write failing tests**

```python
def test_openai_compat_retries_token_parameter_after_supported_400(monkeypatch):
    requests = []

    def post(*args, **kwargs):
        requests.append(kwargs["json"])
        if len(requests) == 1:
            return response(400, "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead.")
        return response(200, {"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(llm_module, "http_post", post)
    assert backend().complete("system", "user") == "ok"
    assert requests == [
        {"model": "test-model", "messages": ANY, "temperature": 0.7, "max_tokens": 123},
        {"model": "test-model", "messages": ANY, "temperature": 0.7, "max_completion_tokens": 123},
    ]

def test_openai_compat_exposes_redacted_provider_400_body(monkeypatch):
    monkeypatch.setattr(llm_module, "http_post", lambda *args, **kwargs: response(400, "bad model: sk-secret-value"))
    with pytest.raises(RuntimeError, match="bad model: \*\*\*"):
        backend(api_key="sk-secret-value").complete("system", "user")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_llm_backend.py -v`

Expected: FAIL because the current backend neither retries with `max_completion_tokens` nor appends provider response text to its error.

- [ ] **Step 3: Implement the smallest request helper and retry branch**

```python
def _openai_compat_error_detail(response) -> str:
    try:
        return response.text or ""
    except Exception:
        return ""

response = http_post(url, json=payload, headers=headers, timeout=self.timeout)
if response.status_code == 400 and all(token in _openai_compat_error_detail(response) for token in ("max_tokens", "max_completion_tokens")):
    retry_payload = dict(payload)
    retry_payload["max_completion_tokens"] = retry_payload.pop("max_tokens")
    response = http_post(url, json=retry_payload, headers=headers, timeout=self.timeout)
response.raise_for_status()
```

Wrap the final error with the response body, then call `redact_secret_text` on the assembled message.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_llm_backend.py -v`

Expected: PASS; the first request uses `max_tokens`, the retry uses only `max_completion_tokens`, and a non-compatible 400 does not get retried.

- [ ] **Step 5: Run targeted regression tests**

Run: `pytest tests/test_llm_backend.py tests/test_historical_snapshot_migration.py -v`

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add app/backends/llm.py tests/test_llm_backend.py docs/superpowers/plans/2026-09-30-openai-token-parameter-compatibility.md
git commit -m "fix: retry OpenAI token parameter compatibility"
```

### Task 2: Marketing failure safety audit

**Files:**
- Inspect: `app/pipeline_runner.py:6650-6840`, `app/pipeline_runner.py:9120-9270`

**Interfaces:**
- Consumes: failed title/marketing result and task metadata.
- Produces: completed video stages without a title-dependent cover or an upload carrying local fallback title candidates.

- [ ] **Step 1: Write a failing regression test only if the audit finds fallback candidates can reach upload**

Use a metadata fixture containing `validation_warning` plus locally derived `titles`, then assert upload rejects it before the browser wrapper is called.

- [ ] **Step 2: Run that test to verify it fails**

Run: `pytest <new-targeted-test> -v`

Expected: FAIL only if fallback candidates remain uploadable.

- [ ] **Step 3: Implement a narrowly scoped metadata marker check if required**

Reject upload only where `validation_warning` proves the marketing model failed; retain the existing ability to manually regenerate titles and cover without rebuilding media.

- [ ] **Step 4: Run the targeted test and the safe validation bundle**

Run:

```bash
python3 -m py_compile app/config.py app/gui.py app/pipeline_runner.py app/upload.py app/vendor/stage5_upload_browser.py app/youtube_ad_suitability.py app/updater.py app/update_tab.py scripts/apply_update.py scripts/build_release_package.py
python3 -m compileall app
pytest tests/test_llm_backend.py -v
```

Expected: all commands exit 0.
