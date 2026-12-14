"""API tests for document summarization, confidence gating, approval workflow, and UI serving."""

import json
from datetime import datetime
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from src.agents.audit_agent import AuditAgent
from src.agents.document_extractor import DocumentExtractionAgent
from src.agents.summary_agent import SummaryAgent
from src.api.main import create_app
from src.db.repository import DocumentRepository
from src.models.document import (
    DocumentMetadata,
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


def _make_mock_summary_agent(
    confidence: float,
    audit_agent: AuditAgent,
    summary_text: str = "Automated document summary.",
) -> SummaryAgent:
    payload = json.dumps(
        {
            "summary_text": summary_text,
            "key_findings": [
                {
                    "finding": "Loan number verified against document text.",
                    "severity": "info",
                    "related_field": "loan_number",
                }
            ],
            "confidence": confidence,
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": payload}}]},
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return SummaryAgent(
        api_key="test-key",
        model="gpt-4o-mini",
        confidence_threshold=0.95,
        audit_agent=audit_agent,
        http_client=client,
    )


def _build_test_app(tmp_path: Path, llm_confidence: float = 0.97):
    db_url = f"sqlite:///{tmp_path / 'test.db'}"
    audit_agent = AuditAgent(log_path=str(tmp_path / "audit.jsonl"))
    summary_agent = _make_mock_summary_agent(
        confidence=llm_confidence, audit_agent=audit_agent
    )
    app = create_app(
        database_url=db_url,
        upload_dir=tmp_path / "uploads",
        extraction_agent=DocumentExtractionAgent(),
        summary_agent=summary_agent,
        audit_agent=audit_agent,
    )
    return app, audit_agent


def _seed_document_with_extraction_and_review(
    app,
    document_id: str = "doc-100",
    field_confidence: float = 0.98,
) -> None:
    session = app.state.session_factory()
    try:
        repo = DocumentRepository(session)
        repo.save_document(
            DocumentMetadata(
                document_id=document_id,
                filename="loan_mod.pdf",
                document_type=DocumentType.LOAN_MODIFICATION,
                upload_timestamp=datetime(2026, 3, 1, 12, 0, 0),
                file_size_bytes=2048,
                mime_type="application/pdf",
            )
        )
        repo.save_extraction(
            ExtractionResult(
                document_id=document_id,
                document_type=DocumentType.LOAN_MODIFICATION,
                status=ExtractionStatus.COMPLETED,
                fields=[
                    ExtractedField(
                        field_name="loan_number",
                        field_value="LN-99901",
                        confidence=field_confidence,
                        page_number=1,
                    ),
                    ExtractedField(
                        field_name="borrower_name",
                        field_value="Alice Smith",
                        confidence=field_confidence,
                        page_number=1,
                    ),
                ],
                raw_text="Loan Modification Agreement for LN-99901 Alice Smith",
                extraction_timestamp=datetime(2026, 3, 1, 12, 1, 0),
            )
        )
        repo.save_review(
            ReviewResult(
                review_id="rev-100",
                correction_id="corr-100",
                loan_number="LN-99901",
                decision=ReviewDecision.AUTO_APPROVED,
                overall_confidence=0.99,
                field_comparisons=[
                    FieldComparison(
                        field_name="loan_number",
                        document_value="LN-99901",
                        record_value="LN-99901",
                        is_match=True,
                        similarity_score=1.0,
                    ),
                    FieldComparison(
                        field_name="borrower_name",
                        document_value="Alice Smith",
                        record_value="Alice Smith",
                        is_match=True,
                        similarity_score=0.98,
                        mismatch_severity=None,
                    ),
                ],
            ),
            document_id=document_id,
        )
    finally:
        session.close()


class TestDocumentSummaryAPI:
    def test_post_summary_with_file_upload(self, tmp_path: Path):
        app, _ = _build_test_app(tmp_path, llm_confidence=0.97)
        client = TestClient(app)

        response = client.post(
            "/documents/doc-upload-1/summary",
            data={"document_type": "loan_modification"},
            files={"file": ("sample.pdf", b"%PDF-1.4 fake content", "application/pdf")},
        )
        assert response.status_code == 200
        body = response.json()

        assert body["document_id"] == "doc-upload-1"
        assert body["summary"] == "Automated document summary."
        assert isinstance(body["key_findings"], list)
        assert body["confidence"] == 0.97
        # Stub PDFExtractor produces 0.0 field confidences, so confidence gate marks pending_approval
        assert body["status"] == "pending_approval"
        assert body["extraction_result"]["document_id"] == "doc-upload-1"
        assert body["extraction_result"]["document_type"] == "loan_modification"
        assert body["extraction_result"]["status"] == "completed"
        assert isinstance(body["extraction_result"]["fields"], list)

    def test_post_summary_for_existing_high_confidence_document_auto_approves(
        self, tmp_path: Path
    ):
        app, _ = _build_test_app(tmp_path, llm_confidence=0.98)
        _seed_document_with_extraction_and_review(
            app, document_id="doc-high", field_confidence=0.99
        )
        client = TestClient(app)

        response = client.post("/documents/doc-high/summary")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "approved"
        assert body["confidence"] == 0.98
        assert body["extraction_result"]["document_id"] == "doc-high"

        # GET /documents/{id} returns extraction + review + summary
        doc_resp = client.get("/documents/doc-high")
        assert doc_resp.status_code == 200
        doc_body = doc_resp.json()
        assert doc_body["extraction_result"]["fields"][0]["field_name"] == "loan_number"
        assert doc_body["review_result"]["decision"] == "auto_approved"
        assert doc_body["summary"]["status"] == "approved"

    def test_low_confidence_pending_approval_and_approve_flow(self, tmp_path: Path):
        app, audit_agent = _build_test_app(tmp_path, llm_confidence=0.84)
        _seed_document_with_extraction_and_review(
            app, document_id="doc-low", field_confidence=0.99
        )
        client = TestClient(app)

        gen_resp = client.post("/documents/doc-low/summary")
        assert gen_resp.status_code == 200
        summary_data = gen_resp.json()
        assert summary_data["status"] == "pending_approval"
        summary_id = summary_data["summary_id"]

        approve_resp = client.post(
            f"/summaries/{summary_id}/approve",
            json={"approved_by": "qa-reviewer"},
        )
        assert approve_resp.status_code == 200
        approved = approve_resp.json()
        assert approved["status"] == "approved"
        assert approved["approved_by"] == "qa-reviewer"
        assert approved["approved_at"] is not None

        # Verify persisted via GET /documents/{id}
        doc_resp = client.get("/documents/doc-low")
        assert doc_resp.status_code == 200
        assert doc_resp.json()["summary"]["status"] == "approved"
        assert doc_resp.json()["summary"]["approved_by"] == "qa-reviewer"

        # Second approval attempt returns 409 Conflict
        dup_resp = client.post(
            f"/summaries/{summary_id}/approve",
            json={"approved_by": "another-reviewer"},
        )
        assert dup_resp.status_code == 409

        # Audit log captured both generation and approval
        actions = [e.action for e in audit_agent.entries]
        assert "summary_generation" in actions
        assert "summary_approval" in actions

    def test_low_confidence_reject_flow(self, tmp_path: Path):
        app, audit_agent = _build_test_app(tmp_path, llm_confidence=0.72)
        _seed_document_with_extraction_and_review(
            app, document_id="doc-rej", field_confidence=0.97
        )
        client = TestClient(app)

        gen_resp = client.post("/documents/doc-rej/summary")
        assert gen_resp.status_code == 200
        summary_id = gen_resp.json()["summary_id"]
        assert gen_resp.json()["status"] == "pending_approval"

        reject_resp = client.post(
            f"/summaries/{summary_id}/reject",
            json={"rejected_by": "compliance-officer", "reason": "Hallucinated rate"},
        )
        assert reject_resp.status_code == 200
        rejected = reject_resp.json()
        assert rejected["status"] == "rejected"
        assert rejected["approved_by"] == "compliance-officer"
        assert rejected["rejection_reason"] == "Hallucinated rate"

        # Audit log recorded the rejection
        assert any(
            e.action == "summary_approval" and e.metadata.get("status") == "rejected"
            for e in audit_agent.entries
        )

    def test_not_found_endpoints(self, tmp_path: Path):
        app, _ = _build_test_app(tmp_path)
        client = TestClient(app)

        assert client.get("/documents/nonexistent").status_code == 404
        assert client.post("/documents/nonexistent/summary").status_code == 404
        assert client.post("/summaries/sum-missing/approve").status_code == 404
        assert client.post("/summaries/sum-missing/reject").status_code == 404

    def test_ui_index_served_at_root(self, tmp_path: Path):
        app, _ = _build_test_app(tmp_path)
        client = TestClient(app)

        resp = client.get("/")
        assert resp.status_code == 200
        assert "Document Review Automation" in resp.text

        ui_resp = client.get("/ui/")
        assert ui_resp.status_code == 200
        assert "Document Review Automation" in ui_resp.text
