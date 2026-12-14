"""Repository providing CRUD operations for documents, extractions, reviews, and summaries."""

import json
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from src.db.models import (
    DocumentRecord,
    DocumentSummaryRecord,
    ExtractionResultRecord,
    ReviewResultRecord,
)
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
from src.models.summary import DocumentSummary, KeyFinding, SummaryStatus


class DocumentRepository:
    """CRUD data access layer backed by SQLAlchemy Session."""

    def __init__(self, session: Session) -> None:
        self.session = session

    # ---- Document CRUD ----

    def save_document(
        self,
        metadata: DocumentMetadata,
        file_path: Optional[str] = None,
    ) -> DocumentRecord:
        record = self.session.get(DocumentRecord, metadata.document_id)
        if record is None:
            record = DocumentRecord(
                document_id=metadata.document_id,
                filename=metadata.filename,
                document_type=metadata.document_type.value,
                mime_type=metadata.mime_type,
                file_size_bytes=metadata.file_size_bytes,
                page_count=metadata.page_count,
                source_system=metadata.source_system,
                file_path=file_path,
                upload_timestamp=metadata.upload_timestamp,
            )
            self.session.add(record)
        else:
            record.filename = metadata.filename
            record.document_type = metadata.document_type.value
            record.mime_type = metadata.mime_type
            record.file_size_bytes = metadata.file_size_bytes
            record.page_count = metadata.page_count
            record.source_system = metadata.source_system
            if file_path is not None:
                record.file_path = file_path
            record.upload_timestamp = metadata.upload_timestamp
        self.session.commit()
        self.session.refresh(record)
        return record

    def get_document(self, document_id: str) -> Optional[DocumentRecord]:
        return self.session.get(DocumentRecord, document_id)

    def list_documents(self) -> list[DocumentRecord]:
        return (
            self.session.query(DocumentRecord)
            .order_by(DocumentRecord.upload_timestamp.desc())
            .all()
        )

    # ---- ExtractionResult CRUD ----

    def save_extraction(self, result: ExtractionResult) -> ExtractionResultRecord:
        fields_payload = [
            {
                "field_name": f.field_name,
                "field_value": str(f.field_value),
                "confidence": f.confidence,
                "page_number": f.page_number,
                "bounding_box": f.bounding_box,
            }
            for f in result.fields
        ]
        record = ExtractionResultRecord(
            document_id=result.document_id,
            document_type=result.document_type.value,
            status=result.status.value,
            fields_json=json.dumps(fields_payload),
            raw_text=result.raw_text,
            extraction_timestamp=result.extraction_timestamp or datetime.utcnow(),
            error_message=result.error_message,
        )
        self.session.add(record)
        self.session.commit()
        self.session.refresh(record)
        return record

    def get_latest_extraction(self, document_id: str) -> Optional[ExtractionResult]:
        record = (
            self.session.query(ExtractionResultRecord)
            .filter(ExtractionResultRecord.document_id == document_id)
            .order_by(ExtractionResultRecord.id.desc())
            .first()
        )
        if record is None:
            return None
        return self._extraction_from_orm(record)

    # ---- ReviewResult CRUD ----

    def save_review(
        self,
        result: ReviewResult,
        document_id: Optional[str] = None,
    ) -> ReviewResultRecord:
        comparisons_payload = [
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
            for fc in result.field_comparisons
        ]
        record = self.session.get(ReviewResultRecord, result.review_id)
        if record is None:
            record = ReviewResultRecord(
                review_id=result.review_id,
                document_id=document_id,
                correction_id=result.correction_id,
                loan_number=result.loan_number,
                decision=result.decision.value,
                overall_confidence=result.overall_confidence,
                field_comparisons_json=json.dumps(comparisons_payload),
                reviewed_at=result.reviewed_at,
                reviewer_notes=result.reviewer_notes,
                escalation_reason=result.escalation_reason,
            )
            self.session.add(record)
        else:
            record.document_id = document_id
            record.decision = result.decision.value
            record.overall_confidence = result.overall_confidence
            record.field_comparisons_json = json.dumps(comparisons_payload)
            record.reviewed_at = result.reviewed_at
            record.reviewer_notes = result.reviewer_notes
            record.escalation_reason = result.escalation_reason
        self.session.commit()
        self.session.refresh(record)
        return record

    def get_latest_review(self, document_id: str) -> Optional[ReviewResult]:
        record = (
            self.session.query(ReviewResultRecord)
            .filter(ReviewResultRecord.document_id == document_id)
            .order_by(ReviewResultRecord.reviewed_at.desc())
            .first()
        )
        if record is None:
            return None
        return self._review_from_orm(record)

    # ---- DocumentSummary CRUD ----

    def save_summary(
        self,
        summary: DocumentSummary,
        review_id: Optional[str] = None,
    ) -> DocumentSummaryRecord:
        findings_payload = [
            {
                "finding": kf.finding,
                "severity": kf.severity,
                "related_field": kf.related_field,
            }
            for kf in summary.key_findings
        ]
        is_final = summary.status == SummaryStatus.APPROVED
        record = self.session.get(DocumentSummaryRecord, summary.summary_id)
        if record is None:
            record = DocumentSummaryRecord(
                summary_id=summary.summary_id,
                document_id=summary.document_id,
                review_id=review_id,
                summary_text=summary.summary_text,
                key_findings_json=json.dumps(findings_payload),
                confidence=summary.confidence,
                extraction_confidence=summary.extraction_confidence,
                model=summary.model,
                status=summary.status.value,
                is_final=is_final,
                generated_at=summary.generated_at,
                approved_by=summary.approved_by,
                approved_at=summary.approved_at,
                rejection_reason=summary.rejection_reason,
            )
            self.session.add(record)
        else:
            record.summary_text = summary.summary_text
            record.key_findings_json = json.dumps(findings_payload)
            record.confidence = summary.confidence
            record.extraction_confidence = summary.extraction_confidence
            record.model = summary.model
            record.status = summary.status.value
            record.is_final = is_final
            record.approved_by = summary.approved_by
            record.approved_at = summary.approved_at
            record.rejection_reason = summary.rejection_reason
        self.session.commit()
        self.session.refresh(record)
        return record

    def get_summary(self, summary_id: str) -> Optional[DocumentSummary]:
        record = self.session.get(DocumentSummaryRecord, summary_id)
        if record is None:
            return None
        return self._summary_from_orm(record)

    def get_latest_summary(self, document_id: str) -> Optional[DocumentSummary]:
        record = (
            self.session.query(DocumentSummaryRecord)
            .filter(DocumentSummaryRecord.document_id == document_id)
            .order_by(DocumentSummaryRecord.generated_at.desc())
            .first()
        )
        if record is None:
            return None
        return self._summary_from_orm(record)

    def approve_summary(
        self,
        summary_id: str,
        approved_by: str,
    ) -> Optional[DocumentSummary]:
        record = self.session.get(DocumentSummaryRecord, summary_id)
        if record is None:
            return None
        record.status = SummaryStatus.APPROVED.value
        record.is_final = True
        record.approved_by = approved_by
        record.approved_at = datetime.utcnow()
        record.rejection_reason = None
        self.session.commit()
        self.session.refresh(record)
        return self._summary_from_orm(record)

    def reject_summary(
        self,
        summary_id: str,
        rejected_by: str,
        reason: Optional[str] = None,
    ) -> Optional[DocumentSummary]:
        record = self.session.get(DocumentSummaryRecord, summary_id)
        if record is None:
            return None
        record.status = SummaryStatus.REJECTED.value
        record.is_final = False
        record.approved_by = rejected_by
        record.approved_at = datetime.utcnow()
        record.rejection_reason = reason
        self.session.commit()
        self.session.refresh(record)
        return self._summary_from_orm(record)

    # ---- ORM -> Dataclass converters ----

    @staticmethod
    def _extraction_from_orm(record: ExtractionResultRecord) -> ExtractionResult:
        raw_fields = json.loads(record.fields_json or "[]")
        fields = [
            ExtractedField(
                field_name=item["field_name"],
                field_value=str(item["field_value"]),
                confidence=float(item["confidence"]),
                page_number=int(item.get("page_number", 1)),
                bounding_box=item.get("bounding_box"),
            )
            for item in raw_fields
        ]
        return ExtractionResult(
            document_id=record.document_id,
            document_type=DocumentType(record.document_type),
            status=ExtractionStatus(record.status),
            fields=fields,
            raw_text=record.raw_text or "",
            extraction_timestamp=record.extraction_timestamp,
            error_message=record.error_message,
        )

    @staticmethod
    def _review_from_orm(record: ReviewResultRecord) -> ReviewResult:
        raw_comparisons = json.loads(record.field_comparisons_json or "[]")
        comparisons = [
            FieldComparison(
                field_name=item["field_name"],
                document_value=str(item["document_value"]),
                record_value=str(item["record_value"]),
                is_match=bool(item["is_match"]),
                similarity_score=float(item["similarity_score"]),
                mismatch_severity=(
                    MismatchSeverity(item["mismatch_severity"])
                    if item.get("mismatch_severity")
                    else None
                ),
                notes=item.get("notes", ""),
            )
            for item in raw_comparisons
        ]
        return ReviewResult(
            review_id=record.review_id,
            correction_id=record.correction_id,
            loan_number=record.loan_number,
            decision=ReviewDecision(record.decision),
            overall_confidence=float(record.overall_confidence),
            field_comparisons=comparisons,
            reviewed_at=record.reviewed_at,
            reviewer_notes=record.reviewer_notes or "",
            escalation_reason=record.escalation_reason,
        )

    @staticmethod
    def _summary_from_orm(record: DocumentSummaryRecord) -> DocumentSummary:
        raw_findings = json.loads(record.key_findings_json or "[]")
        findings = [
            KeyFinding(
                finding=item["finding"],
                severity=item["severity"],
                related_field=item.get("related_field"),
            )
            for item in raw_findings
        ]
        return DocumentSummary(
            summary_id=record.summary_id,
            document_id=record.document_id,
            summary_text=record.summary_text,
            key_findings=findings,
            confidence=float(record.confidence),
            extraction_confidence=(
                float(record.extraction_confidence)
                if record.extraction_confidence is not None
                else None
            ),
            model=record.model,
            generated_at=record.generated_at,
            status=SummaryStatus(record.status),
            approved_by=record.approved_by,
            approved_at=record.approved_at,
            rejection_reason=record.rejection_reason,
        )
