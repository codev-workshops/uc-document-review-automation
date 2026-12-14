"""Tests for the LLM Summary Agent, confidence gating, schema, and audit logging."""

import json
import tempfile
from pathlib import Path

import httpx
import pytest

from src.agents.audit_agent import AuditAgent
from src.agents.summary_agent import SummaryAgent, SummaryGenerationError
from src.models.document import (
    DocumentType,
    ExtractedField,
    ExtractionResult,
    ExtractionStatus,
)
from src.models.review_result import (
    FieldComparison,
    MismatchSeverity,
    ReviewDecision,
    ReviewResult,
)
from src.models.summary import SummaryStatus


def _make_extraction(
    document_id: str = "doc-001",
    field_confidence: float = 0.98,
) -> ExtractionResult:
    return ExtractionResult(
        document_id=document_id,
        document_type=DocumentType.LOAN_MODIFICATION,
        status=ExtractionStatus.COMPLETED,
        fields=[
            ExtractedField(
                field_name="loan_number",
                field_value="LN-100234",
                confidence=field_confidence,
                page_number=1,
            ),
            ExtractedField(
                field_name="borrower_name",
                field_value="Jane Doe",
                confidence=field_confidence,
                page_number=1,
            ),
            ExtractedField(
                field_name="new_interest_rate",
                field_value="5.25%",
                confidence=field_confidence,
                page_number=2,
            ),
        ],
        raw_text="Loan Modification Agreement for loan LN-100234, borrower Jane Doe, rate 5.25%.",
    )


def _mock_openai_client(content: str, status_code: int = 200) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer test-key"
        return httpx.Response(
            status_code=status_code,
            json={
                "id": "chatcmpl-test",
                "choices": [{"message": {"role": "assistant", "content": content}}],
            },
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


class TestSummaryAgent:
    def test_high_confidence_auto_approves_summary(self):
        payload = json.dumps(
            {
                "summary_text": "Loan modification for LN-100234 reduces rate to 5.25%.",
                "key_findings": [
                    {
                        "finding": "Interest rate updated to 5.25%",
                        "severity": "info",
                        "related_field": "new_interest_rate",
                    }
                ],
                "confidence": 0.97,
            }
        )
        client = _mock_openai_client(payload)
        agent = SummaryAgent(
            api_key="test-key",
            model="gpt-4o-mini",
            confidence_threshold=0.95,
            http_client=client,
        )

        summary = agent.summarize(_make_extraction(field_confidence=0.98))
        assert summary.document_id == "doc-001"
        assert summary.status == SummaryStatus.APPROVED
        assert summary.confidence == pytest.approx(0.97)
        assert summary.extraction_confidence == pytest.approx(0.98)
        assert summary.model == "gpt-4o-mini"
        assert len(summary.key_findings) == 1
        assert summary.key_findings[0].related_field == "new_interest_rate"
        assert summary.generated_at is not None

    def test_low_summary_confidence_marks_pending_approval(self):
        payload = json.dumps(
            {
                "summary_text": "Partial summary with uncertain maturity date.",
                "key_findings": [
                    {
                        "finding": "Ambiguous effective date in raw text",
                        "severity": "warning",
                        "related_field": "modification_date",
                    }
                ],
                "confidence": 0.82,
            }
        )
        client = _mock_openai_client(payload)
        agent = SummaryAgent(
            api_key="test-key",
            model="gpt-4o-mini",
            confidence_threshold=0.95,
            http_client=client,
        )

        summary = agent.summarize(_make_extraction(field_confidence=0.99))
        assert summary.status == SummaryStatus.PENDING_APPROVAL
        assert summary.confidence == pytest.approx(0.82)

    def test_low_extraction_confidence_marks_pending_approval(self):
        payload = json.dumps(
            {
                "summary_text": "Summary generated from low-confidence OCR fields.",
                "key_findings": [],
                "confidence": 0.99,
            }
        )
        client = _mock_openai_client(payload)
        agent = SummaryAgent(
            api_key="test-key",
            model="gpt-4o-mini",
            confidence_threshold=0.95,
            http_client=client,
        )

        summary = agent.summarize(_make_extraction(field_confidence=0.80))
        assert summary.status == SummaryStatus.PENDING_APPROVAL
        assert summary.extraction_confidence == pytest.approx(0.80)

    def test_includes_optional_review_result_in_prompt(self):
        captured_body: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured_body.update(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "summary_text": "Borrower name mismatch flagged.",
                                        "key_findings": [
                                            {
                                                "finding": "Borrower name differs from loan record",
                                                "severity": "warning",
                                                "related_field": "borrower_name",
                                            }
                                        ],
                                        "confidence": 0.96,
                                    }
                                )
                            }
                        }
                    ]
                },
            )

        review = ReviewResult(
            review_id="rev-1234",
            correction_id="corr-001",
            loan_number="LN-100234",
            decision=ReviewDecision.MANUAL_REVIEW,
            overall_confidence=0.91,
            field_comparisons=[
                FieldComparison(
                    field_name="borrower_name",
                    document_value="Jane Doe",
                    record_value="Jane M. Doe",
                    is_match=False,
                    similarity_score=0.91,
                    mismatch_severity=MismatchSeverity.WARNING,
                )
            ],
        )

        client = httpx.Client(transport=httpx.MockTransport(handler))
        agent = SummaryAgent(api_key="test-key", model="gpt-4o-mini", http_client=client)
        summary = agent.summarize(_make_extraction(field_confidence=0.98), review_result=review)

        assert summary.status == SummaryStatus.APPROVED
        user_msg = captured_body["messages"][1]["content"]
        assert "rev-1234" in user_msg
        assert "manual_review" in user_msg

    def test_invalid_json_raises_error(self):
        client = _mock_openai_client("not valid json")
        agent = SummaryAgent(api_key="test-key", http_client=client)
        with pytest.raises(SummaryGenerationError, match="invalid JSON"):
            agent.summarize(_make_extraction())

    def test_schema_validation_failure_raises_error(self):
        bad_payload = json.dumps(
            {
                "summary_text": "Summary with invalid confidence",
                "key_findings": [{"finding": "x", "severity": "invalid_level"}],
                "confidence": 1.5,
            }
        )
        client = _mock_openai_client(bad_payload)
        agent = SummaryAgent(api_key="test-key", http_client=client)
        with pytest.raises(SummaryGenerationError, match="schema validation"):
            agent.summarize(_make_extraction())

    def test_missing_api_key_raises_error(self):
        agent = SummaryAgent(api_key="")
        with pytest.raises(SummaryGenerationError, match="OPENAI_API_KEY"):
            agent.summarize(_make_extraction())

    def test_audit_agent_logs_summary_generation_and_approval(self):
        tmp_dir = tempfile.mkdtemp()
        log_path = str(Path(tmp_dir) / "audit.jsonl")
        audit = AuditAgent(log_path=log_path)

        payload = json.dumps(
            {
                "summary_text": "Needs review.",
                "key_findings": [],
                "confidence": 0.85,
            }
        )
        client = _mock_openai_client(payload)
        agent = SummaryAgent(api_key="test-key", audit_agent=audit, http_client=client)
        summary = agent.summarize(_make_extraction(field_confidence=0.98))

        summary.status = SummaryStatus.APPROVED
        summary.approved_by = "analyst-1"
        audit.log_summary_approval(summary)

        assert len(audit.entries) == 2
        assert audit.entries[0].action == "summary_generation"
        assert audit.entries[1].action == "summary_approval"
        assert audit.entries[1].metadata["approved_by"] == "analyst-1"

        lines = Path(log_path).read_text().strip().splitlines()
        assert len(lines) == 2
        assert json.loads(lines[0])["action"] == "summary_generation"
        assert json.loads(lines[1])["action"] == "summary_approval"

    def test_summary_json_schema_exists_and_is_valid(self):
        schema_path = Path("data/schemas/summary_schema.json")
        assert schema_path.exists()
        schema = json.loads(schema_path.read_text())
        assert schema["$schema"] == "http://json-schema.org/draft-07/schema#"
        assert schema["title"] == "DocumentSummary"
        assert "pending_approval" in schema["properties"]["status"]["enum"]
        assert "approved" in schema["properties"]["status"]["enum"]
        assert "rejected" in schema["properties"]["status"]["enum"]
