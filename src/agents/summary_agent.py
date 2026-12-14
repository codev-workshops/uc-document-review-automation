"""Summary Agent — generates structured LLM summaries with confidence gating."""

import json
import logging
import os
from datetime import datetime
from typing import Literal, Optional

import httpx
from pydantic import BaseModel, Field, ValidationError

from src.agents.audit_agent import AuditAgent
from src.agents.decision_agent import DEFAULT_CONFIDENCE_THRESHOLD
from src.models.document import ExtractionResult
from src.models.review_result import ReviewResult
from src.models.summary import DocumentSummary, KeyFinding, SummaryStatus

logger = logging.getLogger(__name__)

DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_OPENAI_API_URL = "https://api.openai.com/v1/chat/completions"

SYSTEM_PROMPT = (
    "You are a mortgage document review analyst. Given extracted document fields, "
    "raw text, and optional comparison/review results, produce a concise, factual "
    "summary and list of key findings.\n"
    "Respond ONLY with a valid JSON object matching this exact schema:\n"
    "{\n"
    '  "summary_text": "<concise summary string>",\n'
    '  "key_findings": [\n'
    '    {"finding": "<description>", "severity": "info|warning|critical", "related_field": "<field_name or null>"}\n'
    "  ],\n"
    '  "confidence": <number between 0.0 and 1.0>\n'
    "}\n"
    "Do not include markdown code fences or any text outside the JSON object."
)


class KeyFindingPayload(BaseModel):
    finding: str = Field(..., min_length=1)
    severity: Literal["info", "warning", "critical"]
    related_field: Optional[str] = None


class LLMSummaryPayload(BaseModel):
    summary_text: str = Field(..., min_length=1)
    key_findings: list[KeyFindingPayload] = Field(default_factory=list)
    confidence: float = Field(..., ge=0.0, le=1.0)


class SummaryGenerationError(RuntimeError):
    """Raised when the LLM summary request or response validation fails."""


class SummaryAgent:
    """Generates structured LLM summaries for extracted documents."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        api_url: Optional[str] = None,
        confidence_threshold: Optional[float] = None,
        audit_agent: Optional[AuditAgent] = None,
        timeout: float = 30.0,
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")
        self.model = model or os.getenv("OPENAI_MODEL", DEFAULT_OPENAI_MODEL)
        self.api_url = api_url or os.getenv("OPENAI_API_URL", DEFAULT_OPENAI_API_URL)
        if confidence_threshold is not None:
            self.confidence_threshold = confidence_threshold
        else:
            env_threshold = os.getenv("CONFIDENCE_THRESHOLD")
            self.confidence_threshold = (
                float(env_threshold) if env_threshold else DEFAULT_CONFIDENCE_THRESHOLD
            )
        self.audit_agent = audit_agent
        self.timeout = timeout
        self._http_client = http_client

    def summarize(
        self,
        extraction: ExtractionResult,
        review_result: Optional[ReviewResult] = None,
    ) -> DocumentSummary:
        """Call OpenAI to summarize an ExtractionResult (and optional ReviewResult)."""
        if not self.api_key:
            raise SummaryGenerationError("OPENAI_API_KEY is not configured")

        user_prompt = self._build_prompt(extraction, review_result)
        raw_content = self._call_openai(user_prompt)
        payload = self._parse_and_validate(raw_content)

        extraction_confidence = self._compute_extraction_confidence(extraction)
        if (
            payload.confidence < self.confidence_threshold
            or extraction_confidence < self.confidence_threshold
        ):
            status = SummaryStatus.PENDING_APPROVAL
        else:
            status = SummaryStatus.APPROVED

        summary = DocumentSummary(
            document_id=extraction.document_id,
            summary_text=payload.summary_text,
            key_findings=[
                KeyFinding(
                    finding=kf.finding,
                    severity=kf.severity,
                    related_field=kf.related_field,
                )
                for kf in payload.key_findings
            ],
            confidence=payload.confidence,
            model=self.model,
            generated_at=datetime.utcnow(),
            status=status,
            extraction_confidence=extraction_confidence,
        )

        if self.audit_agent is not None:
            review_id = review_result.review_id if review_result else ""
            self.audit_agent.log_summary_generation(summary, review_id=review_id)

        logger.info(
            "Generated summary %s for document %s (confidence=%.4f, extraction_confidence=%.4f, status=%s)",
            summary.summary_id,
            summary.document_id,
            summary.confidence,
            extraction_confidence,
            summary.status.value,
        )
        return summary

    def _call_openai(self, user_prompt: str) -> str:
        """Invoke the OpenAI Chat Completions API via httpx."""
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        request_body = {
            "model": self.model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        }

        try:
            if self._http_client is not None:
                response = self._http_client.post(
                    self.api_url, headers=headers, json=request_body, timeout=self.timeout
                )
            else:
                with httpx.Client(timeout=self.timeout) as client:
                    response = client.post(
                        self.api_url, headers=headers, json=request_body
                    )
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPError as exc:
            raise SummaryGenerationError(f"OpenAI API request failed: {exc}") from exc
        except ValueError as exc:
            raise SummaryGenerationError(f"Invalid JSON from OpenAI API: {exc}") from exc

        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise SummaryGenerationError(
                f"Unexpected OpenAI API response structure: {data}"
            ) from exc

    @staticmethod
    def _parse_and_validate(raw_content: str) -> LLMSummaryPayload:
        """Parse strict JSON from LLM output and validate with Pydantic."""
        cleaned = raw_content.strip()
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            cleaned = "\n".join(lines).strip()

        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise SummaryGenerationError(f"LLM returned invalid JSON: {exc}") from exc

        try:
            return LLMSummaryPayload.model_validate(parsed)
        except ValidationError as exc:
            raise SummaryGenerationError(
                f"LLM JSON failed schema validation: {exc}"
            ) from exc

    @staticmethod
    def _compute_extraction_confidence(extraction: ExtractionResult) -> float:
        """Compute overall extraction confidence as the mean of field confidences."""
        if not extraction.fields:
            return 0.0
        return sum(f.confidence for f in extraction.fields) / len(extraction.fields)

    @staticmethod
    def _build_prompt(
        extraction: ExtractionResult,
        review_result: Optional[ReviewResult] = None,
    ) -> str:
        """Build structured user prompt from extraction and optional review result."""
        fields_payload = [
            {
                "field_name": f.field_name,
                "field_value": f.field_value,
                "confidence": f.confidence,
                "page_number": f.page_number,
            }
            for f in extraction.fields
        ]
        prompt_data: dict = {
            "document_id": extraction.document_id,
            "document_type": extraction.document_type.value,
            "extraction_status": extraction.status.value,
            "fields": fields_payload,
            "raw_text": extraction.raw_text,
        }
        if review_result is not None:
            prompt_data["review_result"] = {
                "review_id": review_result.review_id,
                "correction_id": review_result.correction_id,
                "loan_number": review_result.loan_number,
                "decision": review_result.decision.value,
                "overall_confidence": review_result.overall_confidence,
                "escalation_reason": review_result.escalation_reason,
                "field_comparisons": [
                    {
                        "field_name": fc.field_name,
                        "document_value": fc.document_value,
                        "record_value": fc.record_value,
                        "is_match": fc.is_match,
                        "similarity_score": fc.similarity_score,
                        "mismatch_severity": (
                            fc.mismatch_severity.value if fc.mismatch_severity else None
                        ),
                    }
                    for fc in review_result.field_comparisons
                ],
            }
        return json.dumps(prompt_data, indent=2)
