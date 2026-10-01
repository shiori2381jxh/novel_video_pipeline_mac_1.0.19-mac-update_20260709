import json

import httpx
import pytest

from app.backends import llm as llm_module
from app.backends.llm import LLMBackend
from app import pipeline_runner


def _backend(api_key=""):
    return LLMBackend(
        provider="openai",
        base_url="https://relay.example/v1",
        api_key=api_key,
        model="test-model",
        system_prompt="",
        max_tokens=123,
    )


def _response(status_code, body):
    if isinstance(body, dict):
        body = json.dumps(body)
    request = httpx.Request("POST", "https://relay.example/v1/chat/completions")
    return httpx.Response(status_code, text=body, request=request)


def test_openai_compat_retries_with_completion_tokens_after_parameter_400(monkeypatch):
    requests = []

    def fake_post(*args, **kwargs):
        requests.append(kwargs["json"])
        if len(requests) == 1:
            return _response(
                400,
                "Unsupported parameter: 'max_tokens' is not supported with this model. "
                "Use 'max_completion_tokens' instead.",
            )
        return _response(200, {"choices": [{"message": {"content": "completed"}}]})

    monkeypatch.setattr(llm_module, "http_post", fake_post)

    assert _backend().complete("system", "user") == "completed"
    assert len(requests) == 2
    assert requests[0]["max_tokens"] == 123
    assert "max_completion_tokens" not in requests[0]
    assert requests[1]["max_completion_tokens"] == 123
    assert "max_tokens" not in requests[1]


def test_openai_compat_does_not_retry_unrelated_400_and_includes_provider_body(monkeypatch):
    calls = 0

    def fake_post(*args, **kwargs):
        nonlocal calls
        calls += 1
        return _response(400, "Unknown model: test-model")

    monkeypatch.setattr(llm_module, "http_post", fake_post)

    with pytest.raises(RuntimeError, match="Unknown model: test-model"):
        _backend().complete("system", "user")
    assert calls == 1


def test_openai_compat_redacts_provider_error_body(monkeypatch):
    monkeypatch.setattr(
        llm_module,
        "http_post",
        lambda *args, **kwargs: _response(400, "bad credentials: sk-secret-value"),
    )

    with pytest.raises(RuntimeError) as exc_info:
        _backend(api_key="sk-secret-value").complete("system", "user")

    assert "sk-secret-value" not in str(exc_info.value)
    assert "bad credentials:" in str(exc_info.value)


def test_failed_marketing_cache_is_marked_as_not_uploadable(tmp_path):
    (tmp_path / "marketing_candidates.json").write_text(
        json.dumps({"validation_warning": "HTTP 400: token parameter rejected"}),
        encoding="utf-8",
    )

    assert "重新生成标题概梗" in pipeline_runner._marketing_upload_block_reason(
        {"marketing_generation_failed": True}, tmp_path
    )


def test_marketing_cache_with_a_generation_warning_is_not_reused():
    assert pipeline_runner._marketing_cache_has_generation_failure(
        {"validation_warning": "HTTP 400: model not found"}
    )
