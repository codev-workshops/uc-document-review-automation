"""Tests for the DocumentAnalysisAgent, analysis models, and schema contract."""

import json
import re
import tempfile
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from src.agents.analysis_agent import AnalysisParseError, DocumentAnalysisAgent
from src.agents.audit_agent import AuditAgent
from src.llm.client import LLMClient
from src.models.analysis import DocumentAnalysis, Finding, FindingSeverity
from src.models.document import (
    DocumentType,
    ExtractedField,
    ExtractionResult,
    ExtractionStatus,
)

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "data" / "schemas" / "analysis_schema.json"


def _chat_response(content: str, model: str = "gpt-4o-mini") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-test",
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
        },
    )


def _valid_llm_json() -> str:
    return json.dumps(
        {
            "summary": "Loan modification agreement lowers rate to 5.25% effective 2026-04-01.",
            "key_findings": [
                {
                    "title": "Interest rate reduction exceeds standard threshold",
                    "description": "New interest rate of 5.25% differs from prior 6.75%.",
                    "severity": "critical",
                    "related_field": "new_interest_rate",
                },
                {
                    "title": "Maturity date extended",
                    "description": "Loan maturity extended by 60 months.",
                    "severity": "major",
                    "related_field": "new_maturity_date",
                },
                {
                    "title": "Minor address abbreviation",
                    "description": "Street abbreviated as St. in header.",
                    "severity": "minor",
                    "related_field": "property_address",
                },
                {
                    "title": "Document signed by borrower",
                    "description": "Signature block is complete.",
                    "severity": "informational",
                    "related_field": None,
                },
            ],
            "risk_areas": ["Rate reduction requires secondary compliance sign-off"],
            "action_items": ["Verify new_interest_rate against approved modification terms"],
            "confidence": 0.92,
        }
    )


class TestFindingSeverityAndModels:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("critical", FindingSeverity.CRITICAL),
            ("MAJOR", FindingSeverity.MAJOR),
            ("Minor", FindingSeverity.MINOR),
            ("informational", FindingSeverity.INFORMATIONAL),
            (FindingSeverity.CRITICAL, FindingSeverity.CRITICAL),
        ],
    )
    def test_severity_parsing(self, raw, expected):
        assert FindingSeverity.from_value(raw) == expected

    def test_invalid_severity_raises(self):
        with pytest.raises(ValueError):
            FindingSeverity.from_value("blocker")

    def test_confidence_bounds_validated(self):
        with pytest.raises(ValueError):
            DocumentAnalysis(document_id="doc-1", summary="ok", confidence=1.5)
        with pytest.raises(ValueError):
            DocumentAnalysis(document_id="doc-1", summary="ok", confidence=-0.1)

    def test_to_dict_and_to_json_conform_to_schema(self):
        schema = json.loads(SCHEMA_PATH.read_text())
        analysis = DocumentAnalysis(
            document_id="doc-100",
            summary="Summary text",
            key_findings=[
                Finding(
                    title="Rate check",
                    description="Verify rate",
                    severity=FindingSeverity.MAJOR,
                    related_field="new_interest_rate",
                )
            ],
            risk_areas=["Interest rate variance"],
            action_items=["Confirm rate with servicing system"],
            confidence=0.91,
            model="gpt-4o-mini",
            stub_mode=False,
        )

        as_dict = analysis.to_dict()
        as_json = json.loads(analysis.to_json())
        assert as_dict == as_json

        # Check all schema-required top-level keys and allowed keys
        assert set(schema["required"]).issubset(as_dict.keys())
        assert set(as_dict.keys()).issubset(schema["properties"].keys())

        # Validate generated_at ISO-8601 format
        datetime.fromisoformat(as_dict["generated_at"])

        # Validate finding fields against schema constraints
        allowed_severities = set(
            schema["properties"]["key_findings"]["items"]["properties"]["severity"]["enum"]
        )
        field_pattern = re.compile(
            schema["properties"]["key_findings"]["items"]["properties"]["related_field"]["pattern"]
        )
        for finding in as_dict["key_findings"]:
            assert finding["severity"] in allowed_severities
            if finding["related_field"] is not None:
                assert field_pattern.match(finding["related_field"])

        # Round-trip deserialization
        restored = DocumentAnalysis.from_dict(as_dict)
        assert restored.document_id == analysis.document_id
        assert restored.key_findings[0].severity == FindingSeverity.MAJOR


class TestDocumentAnalysisAgent:
    def test_analyze_success_and_severity_classification(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return _chat_response(_valid_llm_json())

        client = LLMClient(
            api_key="sk-test",
            stub_mode=False,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )
        agent = DocumentAnalysisAgent(llm_client=client)

        result = agent.analyze(
            document_id="doc-001",
            content="# Loan Modification\nLoan #1234567890, new rate 5.25%.",
            document_type=DocumentType.LOAN_MODIFICATION,
        )

        assert result.document_id == "doc-001"
        assert result.model == "gpt-4o-mini"
        assert result.stub_mode is False
        assert result.confidence == 0.92
        assert len(result.key_findings) == 4
        assert [f.severity for f in result.key_findings] == [
            FindingSeverity.CRITICAL,
            FindingSeverity.MAJOR,
            FindingSeverity.MINOR,
            FindingSeverity.INFORMATIONAL,
        ]
        assert len(result.critical_findings) == 1
        assert result.critical_findings[0].related_field == "new_interest_rate"

    def test_malformed_json_retries_once_and_succeeds(self):
        requests_seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            requests_seen.append(body)
            if len(requests_seen) == 1:
                return _chat_response("not valid json {")
            return _chat_response(_valid_llm_json())

        client = LLMClient(
            api_key="sk-test",
            stub_mode=False,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )
        agent = DocumentAnalysisAgent(llm_client=client)

        result = agent.analyze(document_id="doc-002", content="Sample loan document text")

        assert len(requests_seen) == 2
        # Corrective retry must include the malformed assistant reply and corrective instruction
        retry_messages = requests_seen[1]["messages"]
        assert any(m["role"] == "assistant" and "not valid json" in m["content"] for m in retry_messages)
        assert "invalid" in retry_messages[-1]["content"].lower()
        assert result.document_id == "doc-002"
        assert result.confidence == 0.92

    def test_malformed_json_twice_raises_typed_error(self):
        attempts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return _chat_response("{still broken json")

        client = LLMClient(
            api_key="sk-test",
            stub_mode=False,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )
        agent = DocumentAnalysisAgent(llm_client=client)

        with pytest.raises(AnalysisParseError) as exc_info:
            agent.analyze(document_id="doc-003", content="Sample loan document text")

        assert attempts == 2
        assert "{still broken json" in exc_info.value.raw_response

    def test_invalid_severity_in_llm_json_retries_and_raises(self):
        attempts = 0
        bad_payload = json.dumps(
            {
                "summary": "Summary",
                "key_findings": [
                    {
                        "title": "Issue",
                        "description": "Details",
                        "severity": "urgent",
                        "related_field": "loan_number",
                    }
                ],
                "risk_areas": [],
                "action_items": [],
                "confidence": 0.8,
            }
        )

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return _chat_response(bad_payload)

        client = LLMClient(
            api_key="sk-test",
            stub_mode=False,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )
        agent = DocumentAnalysisAgent(llm_client=client)

        with pytest.raises(AnalysisParseError):
            agent.analyze(document_id="doc-004", content="Sample text")

        assert attempts == 2

    def test_stub_mode_is_deterministic(self):
        client = LLMClient(stub_mode=True)
        agent = DocumentAnalysisAgent(llm_client=client)

        first = agent.analyze(document_id="doc-stub", content="Loan modification letter")
        second = agent.analyze(document_id="doc-stub", content="Loan modification letter")

        assert first.stub_mode is True
        assert second.stub_mode is True
        assert first.summary == second.summary
        assert first.confidence == second.confidence
        assert [f.to_dict() for f in first.key_findings] == [
            f.to_dict() for f in second.key_findings
        ]
        assert first.risk_areas == second.risk_areas
        assert first.action_items == second.action_items

    def test_extraction_result_enriches_prompt(self):
        captured_messages: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            captured_messages.extend(body["messages"])
            return _chat_response(_valid_llm_json())

        client = LLMClient(
            api_key="sk-test",
            stub_mode=False,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )
        agent = DocumentAnalysisAgent(llm_client=client)

        extraction = ExtractionResult(
            document_id="doc-005",
            document_type=DocumentType.LOAN_MODIFICATION,
            status=ExtractionStatus.COMPLETED,
            fields=[
                ExtractedField(
                    field_name="loan_number",
                    field_value="1234567890",
                    confidence=0.99,
                    page_number=1,
                ),
                ExtractedField(
                    field_name="new_interest_rate",
                    field_value="5.25%",
                    confidence=0.72,
                    page_number=2,
                ),
            ],
        )

        agent.analyze(
            document_id="doc-005",
            content="Raw document content",
            extraction_result=extraction,
        )

        user_prompt = captured_messages[1]["content"]
        assert "loan_modification" in user_prompt
        assert "1234567890" in user_prompt
        assert "new_interest_rate" in user_prompt
        assert "5.25%" in user_prompt

    def test_audit_agent_logs_analysis(self):
        tmp_dir = tempfile.mkdtemp()
        log_path = str(Path(tmp_dir) / "audit.jsonl")
        audit_agent = AuditAgent(log_path=log_path)

        client = LLMClient(stub_mode=True)
        agent = DocumentAnalysisAgent(llm_client=client, audit_agent=audit_agent)

        analysis = agent.analyze(
            document_id="doc-audit-1",
            content="Sample loan document",
            review_id="rev-999",
        )

        assert len(audit_agent.entries) == 1
        entry = audit_agent.entries[0]
        assert entry.action == "document_analysis"
        assert entry.agent_name == "DocumentAnalysisAgent"
        assert entry.review_id == "rev-999"
        assert entry.confidence == analysis.confidence
        assert "doc-audit-1" in entry.input_summary

        lines = Path(log_path).read_text().strip().splitlines()
        assert len(lines) == 1
        persisted = json.loads(lines[0])
        assert persisted["action"] == "document_analysis"
        assert persisted["metadata"]["stub_mode"] == "true"
