"""Tests for the OpenAI-compatible httpx LLM client."""

import json

import httpx
import pytest

from src.llm.client import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    LLMClient,
    LLMConfigurationError,
    LLMRequestError,
)


def _ok_payload(content: str, model: str = "gpt-4o-mini") -> dict:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 12,
            "completion_tokens": 24,
            "total_tokens": 36,
        },
    }


class TestLLMClientConfig:
    def test_defaults_from_env(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-env")
        monkeypatch.setenv("OPENAI_BASE_URL", "https://custom.llm.local/v1/")
        monkeypatch.setenv("OPENAI_MODEL", "custom-model")
        monkeypatch.delenv("LLM_STUB_MODE", raising=False)

        client = LLMClient()
        assert client.api_key == "sk-test-env"
        assert client.base_url == "https://custom.llm.local/v1"
        assert client.model == "custom-model"
        assert client.stub_mode is False

    def test_default_values_when_env_unset(self, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
        monkeypatch.delenv("OPENAI_MODEL", raising=False)
        monkeypatch.delenv("LLM_STUB_MODE", raising=False)

        client = LLMClient()
        assert client.base_url == DEFAULT_BASE_URL
        assert client.model == DEFAULT_MODEL
        assert client.stub_mode is False

    def test_missing_api_key_raises_configuration_error(self, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.delenv("LLM_STUB_MODE", raising=False)

        client = LLMClient(api_key="", stub_mode=False)
        with pytest.raises(LLMConfigurationError):
            client.chat_completion([{"role": "user", "content": "hello"}])


class TestLLMClientHTTP:
    def test_chat_completion_success(self):
        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["auth"] = request.headers.get("Authorization")
            captured["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json=_ok_payload('{"ok": true}', model="gpt-4o-mini"))

        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        client = LLMClient(
            api_key="sk-test-123",
            base_url="https://api.example.com/v1",
            model="gpt-4o-mini",
            stub_mode=False,
            http_client=http_client,
        )

        resp = client.chat_completion(
            messages=[{"role": "user", "content": "Analyze this"}],
            response_format={"type": "json_object"},
        )

        assert resp.content == '{"ok": true}'
        assert resp.model == "gpt-4o-mini"
        assert resp.stub_mode is False
        assert resp.usage["total_tokens"] == 36
        assert captured["url"] == "https://api.example.com/v1/chat/completions"
        assert captured["auth"] == "Bearer sk-test-123"
        assert captured["body"]["response_format"] == {"type": "json_object"}

    def test_retry_on_429_then_succeed(self):
        attempts = 0
        sleeps: list[float] = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts <= 2:
                return httpx.Response(429, text="rate limited")
            return httpx.Response(200, json=_ok_payload("recovered"))

        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        client = LLMClient(
            api_key="sk-test",
            stub_mode=False,
            max_retries=3,
            base_delay=1.0,
            http_client=http_client,
            sleep_fn=sleeps.append,
            jitter_fn=lambda base: 0.1 * base,
        )

        resp = client.chat_completion([{"role": "user", "content": "hi"}])

        assert resp.content == "recovered"
        assert attempts == 3
        assert sleeps == [pytest.approx(1.1), pytest.approx(2.2)]

    def test_retry_on_500_exhausted_raises(self):
        attempts = 0
        sleeps: list[float] = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return httpx.Response(500, text="internal server error")

        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        client = LLMClient(
            api_key="sk-test",
            stub_mode=False,
            max_retries=3,
            base_delay=1.0,
            http_client=http_client,
            sleep_fn=sleeps.append,
            jitter_fn=lambda base: 0.25,
        )

        with pytest.raises(LLMRequestError) as exc_info:
            client.chat_completion([{"role": "user", "content": "hi"}])

        assert exc_info.value.status_code == 500
        assert attempts == 4  # initial attempt + 3 retries
        assert sleeps == [pytest.approx(1.25), pytest.approx(2.25), pytest.approx(4.25)]

    def test_retry_on_timeout_then_succeed(self):
        attempts = 0
        sleeps: list[float] = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise httpx.ReadTimeout("timed out")
            return httpx.Response(200, json=_ok_payload("after-timeout"))

        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        client = LLMClient(
            api_key="sk-test",
            stub_mode=False,
            max_retries=3,
            base_delay=1.0,
            http_client=http_client,
            sleep_fn=sleeps.append,
            jitter_fn=lambda _: 0.0,
        )

        resp = client.chat_completion([{"role": "user", "content": "hi"}])
        assert resp.content == "after-timeout"
        assert attempts == 2
        assert sleeps == [1.0]

    def test_timeout_exhausted_raises(self):
        attempts = 0
        sleeps: list[float] = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            raise httpx.ReadTimeout("timed out")

        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        client = LLMClient(
            api_key="sk-test",
            stub_mode=False,
            max_retries=2,
            base_delay=0.5,
            http_client=http_client,
            sleep_fn=sleeps.append,
            jitter_fn=lambda _: 0.0,
        )

        with pytest.raises(LLMRequestError):
            client.chat_completion([{"role": "user", "content": "hi"}])

        assert attempts == 3
        assert sleeps == [0.5, 1.0]

    @pytest.mark.parametrize("status_code", [400, 401, 403, 404])
    def test_fail_fast_on_non_retryable_4xx(self, status_code):
        attempts = 0
        sleeps: list[float] = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return httpx.Response(status_code, text="client error")

        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        client = LLMClient(
            api_key="sk-test",
            stub_mode=False,
            max_retries=3,
            http_client=http_client,
            sleep_fn=sleeps.append,
        )

        with pytest.raises(LLMRequestError) as exc_info:
            client.chat_completion([{"role": "user", "content": "hi"}])

        assert exc_info.value.status_code == status_code
        assert attempts == 1
        assert sleeps == []


class TestLLMClientStubMode:
    def test_stub_mode_via_env_is_deterministic_and_makes_no_http_calls(self, monkeypatch):
        monkeypatch.setenv("LLM_STUB_MODE", "true")
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)

        def fail_if_called(request: httpx.Request) -> httpx.Response:
            raise AssertionError("HTTP transport should not be called in stub mode")

        http_client = httpx.Client(transport=httpx.MockTransport(fail_if_called))
        client = LLMClient(http_client=http_client)

        messages = [{"role": "user", "content": "Loan modification text"}]
        resp1 = client.chat_completion(messages)
        resp2 = client.chat_completion(messages)

        assert resp1.stub_mode is True
        assert resp2.stub_mode is True
        assert resp1.content == resp2.content
        parsed = json.loads(resp1.content)
        assert "summary" in parsed
        assert "key_findings" in parsed
        assert 0.0 <= parsed["confidence"] <= 1.0
