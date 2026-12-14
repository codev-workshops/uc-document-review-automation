"""Models for LLM-generated document analysis results."""

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional


class FindingSeverity(Enum):
    """Severity classification for document analysis findings."""

    CRITICAL = "critical"
    MAJOR = "major"
    MINOR = "minor"
    INFORMATIONAL = "informational"

    @classmethod
    def from_value(cls, value: "FindingSeverity | str") -> "FindingSeverity":
        """Parse a severity enum member or case-insensitive string."""
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            raise ValueError(f"Invalid FindingSeverity value: {value!r}")
        normalized = value.strip().lower()
        for member in cls:
            if member.value == normalized:
                return member
        valid = ", ".join(m.value for m in cls)
        raise ValueError(
            f"Unknown FindingSeverity {value!r}; expected one of: {valid}"
        )


@dataclass
class Finding:
    """A single finding surfaced during LLM document analysis."""

    title: str
    description: str
    severity: FindingSeverity
    related_field: Optional[str] = None

    def __post_init__(self) -> None:
        if isinstance(self.severity, str):
            self.severity = FindingSeverity.from_value(self.severity)
        elif not isinstance(self.severity, FindingSeverity):
            raise ValueError(f"Invalid severity: {self.severity!r}")
        if not isinstance(self.title, str) or not self.title.strip():
            raise ValueError("Finding title must be a non-empty string")
        if not isinstance(self.description, str):
            raise ValueError("Finding description must be a string")
        if self.related_field is not None:
            if not isinstance(self.related_field, str) or not self.related_field.strip():
                self.related_field = None
            else:
                self.related_field = self.related_field.strip()

    def to_dict(self) -> dict[str, Any]:
        """Serialize this finding to a schema-conformant dictionary."""
        return {
            "title": self.title,
            "description": self.description,
            "severity": self.severity.value,
            "related_field": self.related_field,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Finding":
        """Construct a Finding from a dictionary."""
        if not isinstance(data, dict):
            raise ValueError("Finding data must be a dictionary")
        for required_key in ("title", "description", "severity"):
            if required_key not in data:
                raise ValueError(f"Missing required Finding field: {required_key}")
        return cls(
            title=data["title"],
            description=data["description"],
            severity=FindingSeverity.from_value(data["severity"]),
            related_field=data.get("related_field"),
        )


@dataclass
class DocumentAnalysis:
    """Structured output of LLM-based document analysis."""

    document_id: str
    summary: str
    key_findings: list[Finding] = field(default_factory=list)
    risk_areas: list[str] = field(default_factory=list)
    action_items: list[str] = field(default_factory=list)
    confidence: float = 0.0
    model: str = ""
    generated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    stub_mode: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.document_id, str) or not self.document_id.strip():
            raise ValueError("document_id must be a non-empty string")
        if not isinstance(self.summary, str):
            raise ValueError("summary must be a string")
        if isinstance(self.confidence, bool) or not isinstance(
            self.confidence, (int, float)
        ):
            raise ValueError("confidence must be a number between 0 and 1")
        self.confidence = float(self.confidence)
        if not (0.0 <= self.confidence <= 1.0):
            raise ValueError(
                f"confidence must be between 0.0 and 1.0, got {self.confidence}"
            )
        if isinstance(self.generated_at, str):
            self.generated_at = datetime.fromisoformat(self.generated_at)

    @property
    def critical_findings(self) -> list[Finding]:
        """Return findings classified as critical."""
        return [
            f for f in self.key_findings if f.severity == FindingSeverity.CRITICAL
        ]

    def findings_by_severity(self, severity: FindingSeverity) -> list[Finding]:
        """Return all findings matching the given severity."""
        return [f for f in self.key_findings if f.severity == severity]

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a dictionary conforming to data/schemas/analysis_schema.json."""
        return {
            "document_id": self.document_id,
            "summary": self.summary,
            "key_findings": [f.to_dict() for f in self.key_findings],
            "risk_areas": list(self.risk_areas),
            "action_items": list(self.action_items),
            "confidence": self.confidence,
            "model": self.model,
            "generated_at": self.generated_at.isoformat(),
            "stub_mode": self.stub_mode,
        }

    def to_json(self, indent: Optional[int] = None) -> str:
        """Serialize to a JSON string conforming to data/schemas/analysis_schema.json."""
        return json.dumps(self.to_dict(), indent=indent)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DocumentAnalysis":
        """Construct a DocumentAnalysis from a schema-conformant dictionary."""
        if not isinstance(data, dict):
            raise ValueError("DocumentAnalysis data must be a dictionary")
        return cls(
            document_id=data["document_id"],
            summary=data["summary"],
            key_findings=[
                Finding.from_dict(item) for item in data.get("key_findings", [])
            ],
            risk_areas=list(data.get("risk_areas", [])),
            action_items=list(data.get("action_items", [])),
            confidence=data["confidence"],
            model=data.get("model", ""),
            generated_at=data["generated_at"],
            stub_mode=bool(data.get("stub_mode", False)),
        )
