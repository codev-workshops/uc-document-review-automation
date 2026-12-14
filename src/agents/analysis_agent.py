"""Document Analysis Agent — LLM-powered qualitative analysis of loan documents."""

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Optional, Union

from src.agents.audit_agent import AuditAgent
from src.extractors.pdf_extractor import DOCUMENT_FIELD_MAP
from src.llm.client import LLMClient
from src.models.analysis import DocumentAnalysis, Finding, FindingSeverity
from src.models.document import DocumentType, ExtractionResult

logger = logging.getLogger(__name__)

_SNAKE_CASE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_FENCED_JSON_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL | re.IGNORECASE)

ALL_KNOWN_FIELDS: tuple[str, ...] = tuple(
    sorted({field_name for fields in DOCUMENT_FIELD_MAP.values() for field_name in fields})
)


class DocumentAnalysisError(Exception):
    """Base exception for DocumentAnalysisAgent failures."""


class AnalysisParseError(DocumentAnalysisError):
    """Raised when the LLM output cannot be parsed or validated against the analysis schema."""

    def __init__(self, message: str, raw_response: str = "") -> None:
        super().__init__(message)
        self.raw_response = raw_response


class DocumentAnalysisAgent:
    """Produces structured LLM analysis complementing the rule-based review pipeline."""

    def __init__(
        self,
        llm_client: Optional[LLMClient] = None,
        audit_agent: Optional[AuditAgent] = None,
    ) -> None:
        self.llm_client = llm_client if llm_client is not None else LLMClient()
        self.audit_agent = audit_agent

    def analyze(
        self,
        document_id: str,
        content: str,
        document_type: Optional[Union[DocumentType, str]] = None,
        extraction_result: Optional[ExtractionResult] = None,
        review_id: str = "",
    ) -> DocumentAnalysis:
        """Analyze raw document text or markdown and return a validated DocumentAnalysis.

        Optionally accepts an ExtractionResult to enrich the prompt with extracted fields.
        On malformed JSON or schema validation failure, retries once with a corrective
        prompt before raising AnalysisParseError.
        """
        if not isinstance(document_id, str) or not document_id.strip():
            raise ValueError("document_id must be a non-empty string")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("content must be a non-empty string")

        resolved_doc_type = self._resolve_document_type(document_type, extraction_result)
        messages = self._build_messages(
            document_id=document_id,
            content=content,
            document_type=resolved_doc_type,
            extraction_result=extraction_result,
        )

        logger.info(
            "Starting LLM analysis for document %s (type=%s, stub_mode=%s)",
            document_id,
            resolved_doc_type.value if resolved_doc_type else "unspecified",
            self.llm_client.stub_mode,
        )

        response = self.llm_client.chat_completion(
            messages=messages,
            response_format={"type": "json_object"},
        )

        try:
            analysis = self._parse_and_validate(
                raw_content=response.content,
                document_id=document_id,
                model=response.model,
                stub_mode=response.stub_mode,
            )
        except AnalysisParseError as first_error:
            logger.warning(
                "Malformed LLM JSON for document %s (%s); retrying once with corrective prompt",
                document_id,
                first_error,
            )
            corrective_messages = [
                *messages,
                {"role": "assistant", "content": response.content},
                {
                    "role": "user",
                    "content": (
                        "Your previous response was invalid and could not be parsed "
                        f"against the required JSON schema: {first_error}. "
                        "Return ONLY a valid JSON object matching the exact schema "
                        "with keys: summary (string), key_findings (array of objects "
                        "with title, description, severity in [critical, major, minor, "
                        "informational], and optional snake_case related_field), "
                        "risk_areas (array of strings), action_items (array of strings), "
                        "and confidence (number between 0 and 1)."
                    ),
                },
            ]
            retry_response = self.llm_client.chat_completion(
                messages=corrective_messages,
                response_format={"type": "json_object"},
            )
            analysis = self._parse_and_validate(
                raw_content=retry_response.content,
                document_id=document_id,
                model=retry_response.model,
                stub_mode=retry_response.stub_mode,
            )

        if self.audit_agent is not None:
            self.audit_agent.log_analysis(analysis, review_id=review_id)

        logger.info(
            "Completed LLM analysis for document %s: %d findings, confidence=%.2f",
            document_id,
            len(analysis.key_findings),
            analysis.confidence,
        )
        return analysis

    @staticmethod
    def _resolve_document_type(
        document_type: Optional[Union[DocumentType, str]],
        extraction_result: Optional[ExtractionResult],
    ) -> Optional[DocumentType]:
        if isinstance(document_type, DocumentType):
            return document_type
        if isinstance(document_type, str) and document_type.strip():
            normalized = document_type.strip().lower()
            for member in DocumentType:
                if member.value == normalized:
                    return member
            return DocumentType.OTHER
        if extraction_result is not None:
            return extraction_result.document_type
        return None

    def _build_messages(
        self,
        document_id: str,
        content: str,
        document_type: Optional[DocumentType],
        extraction_result: Optional[ExtractionResult],
    ) -> list[dict[str, str]]:
        expected_fields = (
            DOCUMENT_FIELD_MAP.get(document_type, list(ALL_KNOWN_FIELDS))
            if document_type is not None
            else list(ALL_KNOWN_FIELDS)
        )
        severity_values = ", ".join(s.value for s in FindingSeverity)

        system_prompt = (
            "You are a mortgage and loan document compliance analyst. "
            "Analyze the provided document text and return ONLY a strict JSON object "
            "matching this schema (no prose, no markdown fences):\n"
            "{\n"
            '  "summary": "<concise executive summary of the document>",\n'
            '  "key_findings": [\n'
            "    {\n"
            '      "title": "<short finding title>",\n'
            '      "description": "<detailed explanation>",\n'
            f'      "severity": "<one of: {severity_values}>",\n'
            '      "related_field": "<optional snake_case field name or null>"\n'
            "    }\n"
            "  ],\n"
            '  "risk_areas": ["<risk description>"],\n'
            '  "action_items": ["<concrete next step>"],\n'
            '  "confidence": 0.0\n'
            "}\n"
            "Rules:\n"
            f"- severity MUST be one of: {severity_values}.\n"
            "- confidence MUST be a number between 0.0 and 1.0.\n"
            "- When a finding relates to a loan document field, set related_field to "
            f"a snake_case name from: {', '.join(expected_fields)} (or null if not field-specific)."
        )

        user_sections = [
            f"Document ID: {document_id}",
            f"Document Type: {document_type.value if document_type else 'unspecified'}",
        ]

        if extraction_result is not None:
            field_lines = [
                f"- {f.field_name}: {f.field_value!r} (confidence={f.confidence:.2f}, page={f.page_number})"
                for f in extraction_result.fields
            ]
            fields_block = "\n".join(field_lines) if field_lines else "(no fields extracted)"
            user_sections.append(
                f"Extracted Fields (status={extraction_result.status.value}):\n{fields_block}"
            )

        user_sections.append(f"Document Content:\n{content}")

        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": "\n\n".join(user_sections)},
        ]

    @staticmethod
    def _parse_and_validate(
        raw_content: str,
        document_id: str,
        model: str,
        stub_mode: bool,
    ) -> DocumentAnalysis:
        cleaned = raw_content.strip()
        fence_match = _FENCED_JSON_RE.match(cleaned)
        if fence_match:
            cleaned = fence_match.group(1).strip()

        try:
            payload = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise AnalysisParseError(
                f"Invalid JSON returned by LLM: {exc}",
                raw_response=raw_content,
            ) from exc

        if not isinstance(payload, dict):
            raise AnalysisParseError(
                f"Expected JSON object from LLM, got {type(payload).__name__}",
                raw_response=raw_content,
            )

        required_keys = ("summary", "key_findings", "risk_areas", "action_items", "confidence")
        missing = [k for k in required_keys if k not in payload]
        if missing:
            raise AnalysisParseError(
                f"LLM JSON missing required keys: {', '.join(missing)}",
                raw_response=raw_content,
            )

        summary = payload["summary"]
        if not isinstance(summary, str):
            raise AnalysisParseError(
                "'summary' must be a string",
                raw_response=raw_content,
            )

        raw_findings = payload["key_findings"]
        if not isinstance(raw_findings, list):
            raise AnalysisParseError(
                "'key_findings' must be a list",
                raw_response=raw_content,
            )

        findings: list[Finding] = []
        for idx, item in enumerate(raw_findings):
            try:
                finding = Finding.from_dict(item)
            except ValueError as exc:
                raise AnalysisParseError(
                    f"Invalid finding at index {idx}: {exc}",
                    raw_response=raw_content,
                ) from exc
            if finding.related_field is not None and not _SNAKE_CASE_RE.match(
                finding.related_field
            ):
                raise AnalysisParseError(
                    f"Invalid related_field {finding.related_field!r} at index {idx}: "
                    "must be snake_case",
                    raw_response=raw_content,
                )
            findings.append(finding)

        risk_areas = _validate_string_list(payload["risk_areas"], "risk_areas", raw_content)
        action_items = _validate_string_list(
            payload["action_items"], "action_items", raw_content
        )

        confidence = payload["confidence"]
        try:
            return DocumentAnalysis(
                document_id=document_id,
                summary=summary,
                key_findings=findings,
                risk_areas=risk_areas,
                action_items=action_items,
                confidence=confidence,
                model=model,
                generated_at=datetime.now(timezone.utc),
                stub_mode=stub_mode,
            )
        except ValueError as exc:
            raise AnalysisParseError(str(exc), raw_response=raw_content) from exc


def _validate_string_list(value: Any, field_name: str, raw_content: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise AnalysisParseError(
            f"'{field_name}' must be a list of strings",
            raw_response=raw_content,
        )
    return list(value)
