"""SQLAlchemy ORM models for documents, extractions, reviews, and summaries."""

from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship

from src.db.database import Base


class DocumentRecord(Base):
    """Persisted metadata for an uploaded or registered document."""

    __tablename__ = "documents"

    document_id = Column(String(128), primary_key=True, index=True)
    filename = Column(String(255), nullable=False)
    document_type = Column(String(64), nullable=False)
    mime_type = Column(String(128), nullable=False, default="application/pdf")
    file_size_bytes = Column(Integer, nullable=False, default=0)
    page_count = Column(Integer, nullable=False, default=1)
    source_system = Column(String(128), nullable=False, default="")
    file_path = Column(Text, nullable=True)
    upload_timestamp = Column(DateTime, nullable=False, default=datetime.utcnow)

    extractions = relationship(
        "ExtractionResultRecord",
        back_populates="document",
        cascade="all, delete-orphan",
    )
    reviews = relationship(
        "ReviewResultRecord",
        back_populates="document",
        cascade="all, delete-orphan",
    )
    summaries = relationship(
        "DocumentSummaryRecord",
        back_populates="document",
        cascade="all, delete-orphan",
    )


class ExtractionResultRecord(Base):
    """Persisted extraction result with fields stored as a JSON blob."""

    __tablename__ = "extraction_results"

    id = Column(Integer, primary_key=True, autoincrement=True)
    document_id = Column(
        String(128), ForeignKey("documents.document_id"), nullable=False, index=True
    )
    document_type = Column(String(64), nullable=False)
    status = Column(String(32), nullable=False)
    fields_json = Column(Text, nullable=False, default="[]")
    raw_text = Column(Text, nullable=False, default="")
    extraction_timestamp = Column(DateTime, nullable=True)
    error_message = Column(Text, nullable=True)

    document = relationship("DocumentRecord", back_populates="extractions")


class ReviewResultRecord(Base):
    """Persisted review decision with field comparisons stored as a JSON blob."""

    __tablename__ = "review_results"

    review_id = Column(String(128), primary_key=True, index=True)
    document_id = Column(
        String(128), ForeignKey("documents.document_id"), nullable=True, index=True
    )
    correction_id = Column(String(128), nullable=False)
    loan_number = Column(String(128), nullable=False)
    decision = Column(String(32), nullable=False)
    overall_confidence = Column(Float, nullable=False)
    field_comparisons_json = Column(Text, nullable=False, default="[]")
    reviewed_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    reviewer_notes = Column(Text, nullable=False, default="")
    escalation_reason = Column(Text, nullable=True)

    document = relationship("DocumentRecord", back_populates="reviews")


class DocumentSummaryRecord(Base):
    """Persisted LLM document summary including approval workflow state."""

    __tablename__ = "document_summaries"

    summary_id = Column(String(128), primary_key=True, index=True)
    document_id = Column(
        String(128), ForeignKey("documents.document_id"), nullable=False, index=True
    )
    review_id = Column(String(128), nullable=True)
    summary_text = Column(Text, nullable=False)
    key_findings_json = Column(Text, nullable=False, default="[]")
    confidence = Column(Float, nullable=False)
    extraction_confidence = Column(Float, nullable=True)
    model = Column(String(128), nullable=False)
    status = Column(String(32), nullable=False, default="pending_approval")
    is_final = Column(Boolean, nullable=False, default=False)
    generated_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    approved_by = Column(String(128), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    rejection_reason = Column(Text, nullable=True)

    document = relationship("DocumentRecord", back_populates="summaries")
