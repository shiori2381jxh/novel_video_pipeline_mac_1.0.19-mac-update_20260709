# Short 文案账户选择器 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let Short settings select an existing API account such as “文本站” for Short text generation only.

**Architecture:** Store an optional `short_relay_station` account number; zero inherits the normal text route. The Short LLM constructor resolves this route while the Short settings page exposes the existing account selector.

**Tech Stack:** Python, Tkinter, pytest.

## Global Constraints

- Existing settings with `short_relay_station=0` retain their current behavior.
- API keys remain in the existing account library and are never duplicated into Short settings.

---

### Task 1: Route and UI selector

**Files:**
- Modify: `app/config.py`
- Modify: `app/pipeline_runner.py`
- Modify: `app/gui.py`
- Modify: `tests/test_marketing_contract.py`

**Interfaces:**
- Produces: `_short_llm_route_settings() -> dict` used by `_short_llm()`.
- Consumes: `short_relay_station`, where 0 inherits `_llm_route_settings()` and 1–6 selects the existing relay account.

- [ ] **Step 1: Write the failing test**

```python
def test_short_llm_route_uses_selected_api_account(monkeypatch):
    monkeypatch.setattr(pipeline_runner.config, "get", lambda key, default="": {
        "short_relay_station": 1,
        "relay_station_count": 1,
        "relay_station_1_base_url": "https://api.quickrouter.ai/v1",
        "relay_station_1_api_key": "short-key",
        "relay_station_1_text_model": "gpt-5.6-luna",
    }.get(key, default))
    monkeypatch.setattr(pipeline_runner.config, "llm_provider", "openai")
    monkeypatch.setattr(pipeline_runner.config, "llm_base_url", "https://default.example/v1")
    monkeypatch.setattr(pipeline_runner.config, "llm_api_key", "default-key")
    monkeypatch.setattr(pipeline_runner.config, "llm_model", "default-model")
    assert pipeline_runner._short_llm_route_settings()["base_url"] == "https://api.quickrouter.ai/v1"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_marketing_contract.py::test_short_llm_route_uses_selected_api_account -v`

Expected: FAIL because `_short_llm_route_settings` does not exist.

- [ ] **Step 3: Write minimal implementation**

```python
def _short_llm_route_settings() -> dict:
    route = _llm_route_settings()
    base_url, api_key, selected = _apply_relay_station(
        route["base_url"], route["api_key"], "short_relay_station"
    )
    if selected:
        route.update(base_url=base_url, api_key=api_key,
                     model=_relay_station_model("short_relay_station", "text", route["model"]))
    return route
```

Add `short_relay_station: 0` to the defaults and migration. Use `_short_llm_route_settings()` in `_short_llm()`. In the Short settings page, render `relay_station_combo("Short 文案 API 账户（可选）", "short_relay_station")`; add the setting to integer conversion and route-summary refresh traces.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_marketing_contract.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/config.py app/pipeline_runner.py app/gui.py tests/test_marketing_contract.py
git commit -m "feat: select API account for short copy"
```
