"""OpenAI-compatible chat-completions client built on httpx."""

import json
import logging
import os
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import httpx

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_BASE_DELAY_SECONDS = 1.0

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class LLMClientError(Exception):
    """Base exception for LLM client failures."""


class LLMConfigurationError(LLMClientError):
    """Raised when required LLM client configuration is missing or invalid."""


class LLMRequestError(LLMClientError):
    """Raised when an LLM API request fails."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        response_body: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response_body = response_body


@dataclass
class ChatCompletionResponse:
    """Normalized response from a chat-completions request."""

    content: str
    model: str
    stub_mode: bool = False
    usage: dict[str, int] = field(default_factory=dict)


def _parse_bool_env(value: Optional[str]) -> bool:
    if value is None:
        return False
    return value.strip().lower() in {"1", "true", "yes", "on"}


class LLMClient:
    """OpenAI-compatible chat-completions client with retry and stub support."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        stub_mode: Optional[bool] = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        base_delay: float = DEFAULT_BASE_DELAY_SECONDS,
        http_client: Optional[httpx.Client] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        jitter_fn: Optional[Callable[[float], float]] = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")
        raw_base_url = (
            base_url
            if base_url is not None
            else os.getenv("OPENAI_BASE_URL", DEFAULT_BASE_URL)
        )
        self.base_url = raw_base_url.rstrip("/")
        self.model = (
            model if model is not None else os.getenv("OPENAI_MODEL", DEFAULT_MODEL)
        )
        self.stub_mode = (
            stub_mode
            if stub_mode is not None
            else _parse_bool_env(os.getenv("LLM_STUB_MODE"))
        )
        self.timeout = timeout
        self.max_retries = max_retries
        self.base_delay = base_delay
        self._http_client = http_client
        self._sleep = sleep_fn
        self._jitter = (
            jitter_fn
            if jitter_fn is not None
            else (lambda delay: random.uniform(0.0, delay * 0.25))
        )

    def chat_completion(
        self,
        messages: list[dict[str, str]],
        model: Optional[str] = None,
        temperature: float = 0.0,
        response_format: Optional[dict[str, Any]] = None,
    ) -> ChatCompletionResponse:
        """Send a chat-completions request and return the assistant message content."""
        target_model = model or self.model

        if self.stub_mode:
            logger.info("LLMClient running in stub mode (model=%s)", target_model)
            return self._stub_response(messages=messages, model=target_model)

        if not self.api_key:
            raise LLMConfigurationError(
                "OPENAI_API_KEY is required when LLM_STUB_MODE is disabled"
            )

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": temperature,
        }
        if response_format is not None:
            payload["response_format"] = response_format

        last_error: Optional[Exception] = None
        total_attempts = self.max_retries + 1

        for attempt in range(total_attempts):
            try:
                response = self._post(url=url, headers=headers, payload=payload)
            except httpx.TimeoutException as exc:
                last_error = exc
                if attempt < self.max_retries:
                    delay = self._compute_backoff(attempt)
                    logger.warning(
                        "LLM request timed out (attempt %d/%d); retrying in %.2fs",
                        attempt + 1,
                        total_attempts,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                raise LLMRequestError(
                    f"LLM request timed out after {total_attempts} attempts: {exc}"
                ) from exc
            except httpx.HTTPError as exc:
                raise LLMRequestError(f"LLM HTTP transport error: {exc}") from exc

            status_code = response.status_code

            if 200 <= status_code < 300:
                return self._parse_response(response, fallback_model=target_model)

            if self._is_retryable_status(status_code):
                last_error = LLMRequestError(
                    f"LLM API returned retryable HTTP {status_code}",
                    status_code=status_code,
                    response_body=response.text,
                )
                if attempt < self.max_retries:
                    delay = self._compute_backoff(attempt)
                    logger.warning(
                        "LLM API returned HTTP %d (attempt %d/%d); retrying in %.2fs",
                        status_code,
                        attempt + 1,
                        total_attempts,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                raise last_error

            # Fail fast on non-retryable 4xx (and any other unexpected status)
            raise LLMRequestError(
                f"LLM API request failed with HTTP {status_code}: {response.text}",
                status_code=status_code,
                response_body=response.text,
            )

        raise LLMRequestError(f"LLM request failed: {last_error}")

    def _post(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> httpx.Response:
        if self._http_client is not None:
            return self._http_client.post(
                url,
                headers=headers,
                json=payload,
                timeout=self.timeout,
            )
        with httpx.Client(timeout=self.timeout) as client:
            return client.post(url, headers=headers, json=payload)

    def _compute_backoff(self, attempt: int) -> float:
        base = self.base_delay * (2**attempt)
        jitter = max(0.0, float(self._jitter(base)))
        return base + jitter

    @staticmethod
    def _is_retryable_status(status_code: int) -> bool:
        return status_code in RETRYABLE_STATUS_CODES or 500 <= status_code < 600

    @staticmethod
    def _parse_response(
        response: httpx.Response,
        fallback_model: str,
    ) -> ChatCompletionResponse:
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMRequestError(
                f"LLM API returned non-JSON response body: {exc}",
                status_code=response.status_code,
                response_body=response.text,
            ) from exc

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMRequestError(
                "LLM API response missing 'choices' array",
                status_code=response.status_code,
                response_body=response.text,
            )

        message = choices[0].get("message", {})
        content = message.get("content")
        if not isinstance(content, str):
            raise LLMRequestError(
                "LLM API response missing assistant message content",
                status_code=response.status_code,
                response_body=response.text,
            )

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        return ChatCompletionResponse(
            content=content,
            model=str(data.get("model") or fallback_model),
            stub_mode=False,
            usage={k: int(v) for k, v in usage.items() if isinstance(v, int)},
        )

    @staticmethod
    def _stub_response(
        messages: list[dict[str, str]],
        model: str,
    ) -> ChatCompletionResponse:
        """Return a deterministic canned JSON analysis response for offline testing."""
        canned_payload = {
            "summary": (
                "Deterministic stub analysis: loan document reviewed for key "
                "terms, borrower details, and potential compliance discrepancies."
            ),
            "key_findings": [
                {
                    "title": "Loan identifier verification required",
                    "description": (
                        "Confirm that the loan number in the document matches "
                        "the servicing system record before auto-approval."
                    ),
                    "severity": "major",
                    "related_field": "loan_number",
                },
                {
                    "title": "Borrower and payment terms present",
                    "description": (
                        "Document contains standard borrower identification and "
                        "payment modification language suitable for review."
                    ),
                    "severity": "informational",
                    "related_field": "borrower_name",
                },
            ],
            "risk_areas": [
                "Manual verification recommended when running in stub mode.",
            ],
            "action_items": [
                "Verify loan_number and borrower_name against the loan correction record.",
            ],
            "confidence": 0.85,
        }
        return ChatCompletionResponse(
            content=json.dumps(canned_payload),
            model=model,
            stub_mode=True,
            usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        )
