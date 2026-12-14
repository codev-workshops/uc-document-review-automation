"""Models for LLM-generated document summaries and approval workflow."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional
from uuid import uuid4


class SummaryStatus(Enum):
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    REJECTED = "rejected"


@dataclass
class KeyFinding:
    """A single structured finding identified in a document summary."""

    finding: str
    severity: str  # "info", "warning", "critical"
    related_field: Optional[str] = None


@dataclass
class DocumentSummary:
    """LLM-generated summary of an extracted document and optional review."""

    document_id: str
    summary_text: str
    key_findings: list[KeyFinding] = field(default_factory=list)
    confidence: float = 0.0
    model: str = ""
    generated_at: datetime = field(default_factory=datetime.utcnow)
    summary_id: str = field(default_factory=lambda: f"sum-{uuid4().hex[:8]}")
    status: SummaryStatus = SummaryStatus.PENDING_APPROVAL
    extraction_confidence: Optional[float] = None
    approved_by: Optional[str] = None
    approved_at: Optional[datetime] = None
    rejection_reason: Optional[str] = None
