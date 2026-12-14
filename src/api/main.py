"""FastAPI application exposing document extraction, LLM summarization, and approval endpoints."""

import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv
from fastapi import Body, Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.orm import Session

from src.agents.audit_agent import AuditAgent
from src.agents.document_extractor import DocumentExtractionAgent
from src.agents.summary_agent import SummaryAgent, SummaryGenerationError
from src.db.database import create_session_factory, get_engine, init_db
from src.db.repository import DocumentRepository
from src.models.document import (
    DocumentMetadata,
    DocumentType,
    ExtractionResult,
)
from src.models.review_result import ReviewResult
from src.models.summary import DocumentSummary, SummaryStatus

load_dotenv()

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
UI_DIR = PROJECT_ROOT / "ui"
DEFAULT_UPLOAD_DIR = PROJECT_ROOT / "data" / "uploads"


class ApprovalRequest(BaseModel):
    approved_by: str = "human_reviewer"


class RejectionRequest(BaseModel):
    rejected_by: Optional[str] = None
    approved_by: Optional[str] = None
    reason: Optional[str] = None


def _serialize_extraction(extraction: Optional[ExtractionResult]) -> Optional[dict[str, Any]]:
    if extraction is None:
        return None
    return {
        "document_id": extraction.document_id,
        "document_type": extraction.document_type.value,
        "status": extraction.status.value,
        "fields": [
            {
                "field_name": f.field_name,
                "field_value": str(f.field_value),
                "confidence": f.confidence,
                "page_number": f.page_number,
                **(
                    {"bounding_box": f.bounding_box}
                    if f.bounding_box is not None
                    else {}
                ),
            }
            for f in extraction.fields
        ],
        "raw_text": extraction.raw_text,
        "extraction_timestamp": (
            extraction.extraction_timestamp.isoformat()
            if extraction.extraction_timestamp
            else None
        ),
        "error_message": extraction.error_message,
    }


def _serialize_review(review: Optional[ReviewResult]) -> Optional[dict[str, Any]]:
    if review is None:
        return None
    return {
        "review_id": review.review_id,
        "correction_id": review.correction_id,
        "loan_number": review.loan_number,
        "decision": review.decision.value,
        "overall_confidence": review.overall_confidence,
        "field_comparisons": [
            {
                "field_name": fc.field_name,
                "document_value": str(fc.document_value),
                "record_value": str(fc.record_value),
                "is_match": fc.is_match,
                "similarity_score": fc.similarity_score,
                "mismatch_severity": (
                    fc.mismatch_severity.value if fc.mismatch_severity else None
                ),
                "notes": fc.notes,
            }
            for fc in review.field_comparisons
        ],
        "reviewed_at": review.reviewed_at.isoformat() if review.reviewed_at else None,
        "reviewer_notes": review.reviewer_notes,
        "escalation_reason": review.escalation_reason,
    }


def _serialize_summary(summary: Optional[DocumentSummary]) -> Optional[dict[str, Any]]:
    if summary is None:
        return None
    return {
        "summary_id": summary.summary_id,
        "document_id": summary.document_id,
        "summary": summary.summary_text,
        "key_findings": [
            {
                "finding": kf.finding,
                "severity": kf.severity,
                "related_field": kf.related_field,
            }
            for kf in summary.key_findings
        ],
        "confidence": summary.confidence,
        "extraction_confidence": summary.extraction_confidence,
        "status": summary.status.value,
        "model": summary.model,
        "generated_at": summary.generated_at.isoformat() if summary.generated_at else None,
        "approved_by": summary.approved_by,
        "approved_at": summary.approved_at.isoformat() if summary.approved_at else None,
        "rejection_reason": summary.rejection_reason,
    }


def _parse_document_type(raw_type: Optional[str]) -> DocumentType:
    if not raw_type:
        return DocumentType.LOAN_MODIFICATION
    try:
        return DocumentType(raw_type)
    except ValueError as exc:
        valid = [dt.value for dt in DocumentType]
        raise HTTPException(
            status_code=422,
            detail=f"Invalid document_type '{raw_type}'. Valid values: {valid}",
        ) from exc


def create_app(
    database_url: Optional[str] = None,
    upload_dir: Optional[Path] = None,
    extraction_agent: Optional[DocumentExtractionAgent] = None,
    summary_agent: Optional[SummaryAgent] = None,
    audit_agent: Optional[AuditAgent] = None,
) -> FastAPI:
    """Create and configure the FastAPI application."""
    engine = get_engine(database_url)
    init_db(engine)
    session_factory = create_session_factory(engine)

    uploads_path = Path(upload_dir) if upload_dir else DEFAULT_UPLOAD_DIR
    uploads_path.mkdir(parents=True, exist_ok=True)

    _audit_agent = audit_agent or AuditAgent(
        log_path=os.getenv("AUDIT_LOG_PATH", "./logs/audit.jsonl")
    )
    _extraction_agent = extraction_agent or DocumentExtractionAgent(
        ocr_service_url=os.getenv("OCR_SERVICE_URL"),
        ocr_api_key=os.getenv("OCR_API_KEY"),
    )
    _summary_agent = summary_agent or SummaryAgent(audit_agent=_audit_agent)

    application = FastAPI(
        title="Document Review Automation API",
        version="1.0.0",
        description="Document extraction, comparison review, and confidence-gated LLM summarization.",
    )
    application.state.engine = engine
    application.state.session_factory = session_factory
    application.state.audit_agent = _audit_agent
    application.state.extraction_agent = _extraction_agent
    application.state.summary_agent = _summary_agent

    def get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    @application.get("/health")
    def health_check() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/documents")
    def list_documents(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
        repo = DocumentRepository(db)
        docs = repo.list_documents()
        results: list[dict[str, Any]] = []
        for doc in docs:
            latest_summary = repo.get_latest_summary(doc.document_id)
            latest_review = repo.get_latest_review(doc.document_id)
            results.append(
                {
                    "document_id": doc.document_id,
                    "filename": doc.filename,
                    "document_type": doc.document_type,
                    "mime_type": doc.mime_type,
                    "upload_timestamp": (
                        doc.upload_timestamp.isoformat() if doc.upload_timestamp else None
                    ),
                    "review_decision": (
                        latest_review.decision.value if latest_review else None
                    ),
                    "summary_status": (
                        latest_summary.status.value if latest_summary else None
                    ),
                }
            )
        return results

    @application.get("/documents/{document_id}")
    def get_document(
        document_id: str,
        db: Session = Depends(get_db),
    ) -> dict[str, Any]:
        repo = DocumentRepository(db)
        doc = repo.get_document(document_id)
        if doc is None:
            raise HTTPException(
                status_code=404, detail=f"Document '{document_id}' not found"
            )

        extraction = repo.get_latest_extraction(document_id)
        review = repo.get_latest_review(document_id)
        summary = repo.get_latest_summary(document_id)

        return {
            "document_id": doc.document_id,
            "filename": doc.filename,
            "document_type": doc.document_type,
            "mime_type": doc.mime_type,
            "file_size_bytes": doc.file_size_bytes,
            "page_count": doc.page_count,
            "source_system": doc.source_system,
            "upload_timestamp": (
                doc.upload_timestamp.isoformat() if doc.upload_timestamp else None
            ),
            "extraction_result": _serialize_extraction(extraction),
            "review_result": _serialize_review(review),
            "summary": _serialize_summary(summary),
        }

    @application.post("/documents/{document_id}/summary")
    async def generate_document_summary(
        document_id: str,
        file: Optional[UploadFile] = File(default=None),
        document_type: Optional[str] = Form(default=None),
        db: Session = Depends(get_db),
    ) -> dict[str, Any]:
        repo = DocumentRepository(db)
        extraction: Optional[ExtractionResult] = None

        if file is not None:
            doc_type = _parse_document_type(document_type)
            filename = Path(file.filename or f"{document_id}.pdf").name
            content = await file.read()
            saved_path = uploads_path / f"{document_id}_{filename}"
            saved_path.write_bytes(content)

            mime_type = file.content_type or "application/pdf"
            metadata = DocumentMetadata(
                document_id=document_id,
                filename=filename,
                document_type=doc_type,
                upload_timestamp=datetime.utcnow(),
                file_size_bytes=len(content),
                mime_type=mime_type,
            )
            repo.save_document(metadata, file_path=str(saved_path))

            extraction = _extraction_agent.extract_document(saved_path, metadata)
            extraction.document_id = document_id
            repo.save_extraction(extraction)
            _audit_agent.log_extraction(
                document_id=document_id,
                document_type=doc_type.value,
                field_count=len(extraction.fields),
                status=extraction.status.value,
            )
        else:
            doc = repo.get_document(document_id)
            if doc is None:
                raise HTTPException(
                    status_code=404,
                    detail=(
                        f"Document '{document_id}' not found. "
                        "Upload a file or persist the document first."
                    ),
                )
            extraction = repo.get_latest_extraction(document_id)
            if extraction is None:
                if doc.file_path and Path(doc.file_path).exists():
                    metadata = DocumentMetadata(
                        document_id=doc.document_id,
                        filename=doc.filename,
                        document_type=DocumentType(doc.document_type),
                        upload_timestamp=doc.upload_timestamp or datetime.utcnow(),
                        file_size_bytes=doc.file_size_bytes,
                        mime_type=doc.mime_type,
                        page_count=doc.page_count,
                        source_system=doc.source_system,
                    )
                    extraction = _extraction_agent.extract_document(
                        Path(doc.file_path), metadata
                    )
                    extraction.document_id = document_id
                    repo.save_extraction(extraction)
                    _audit_agent.log_extraction(
                        document_id=document_id,
                        document_type=doc.document_type,
                        field_count=len(extraction.fields),
                        status=extraction.status.value,
                    )
                else:
                    raise HTTPException(
                        status_code=404,
                        detail=f"No extraction result or file found for document '{document_id}'",
                    )

        review = repo.get_latest_review(document_id)

        try:
            summary = _summary_agent.summarize(extraction, review_result=review)
        except SummaryGenerationError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        repo.save_summary(
            summary,
            review_id=review.review_id if review else None,
        )

        serialized = _serialize_summary(summary) or {}
        serialized["extraction_result"] = _serialize_extraction(extraction)
        return serialized

    @application.post("/summaries/{summary_id}/approve")
    def approve_summary(
        summary_id: str,
        payload: Optional[ApprovalRequest] = Body(default=None),
        db: Session = Depends(get_db),
    ) -> dict[str, Any]:
        repo = DocumentRepository(db)
        existing = repo.get_summary(summary_id)
        if existing is None:
            raise HTTPException(
                status_code=404, detail=f"Summary '{summary_id}' not found"
            )
        if existing.status != SummaryStatus.PENDING_APPROVAL:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Summary '{summary_id}' cannot be approved because its status is "
                    f"'{existing.status.value}'"
                ),
            )

        approver = payload.approved_by if payload else "human_reviewer"
        updated = repo.approve_summary(summary_id, approved_by=approver)
        assert updated is not None

        review = repo.get_latest_review(updated.document_id)
        _audit_agent.log_summary_approval(
            updated,
            review_id=review.review_id if review else "",
        )
        return _serialize_summary(updated) or {}

    @application.post("/summaries/{summary_id}/reject")
    def reject_summary(
        summary_id: str,
        payload: Optional[RejectionRequest] = Body(default=None),
        db: Session = Depends(get_db),
    ) -> dict[str, Any]:
        repo = DocumentRepository(db)
        existing = repo.get_summary(summary_id)
        if existing is None:
            raise HTTPException(
                status_code=404, detail=f"Summary '{summary_id}' not found"
            )
        if existing.status != SummaryStatus.PENDING_APPROVAL:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Summary '{summary_id}' cannot be rejected because its status is "
                    f"'{existing.status.value}'"
                ),
            )

        reviewer = "human_reviewer"
        reason = None
        if payload is not None:
            reviewer = payload.rejected_by or payload.approved_by or "human_reviewer"
            reason = payload.reason

        updated = repo.reject_summary(summary_id, rejected_by=reviewer, reason=reason)
        assert updated is not None

        review = repo.get_latest_review(updated.document_id)
        _audit_agent.log_summary_approval(
            updated,
            review_id=review.review_id if review else "",
        )
        return _serialize_summary(updated) or {}

    if UI_DIR.exists():
        application.mount(
            "/ui", StaticFiles(directory=str(UI_DIR), html=True), name="ui"
        )

        @application.get("/", include_in_schema=False)
        def serve_index() -> FileResponse:
            return FileResponse(str(UI_DIR / "index.html"))

    return application


app = create_app()
