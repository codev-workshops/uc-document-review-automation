# LLM Document Analysis Service

## Architecture

`DocumentAnalysisAgent` (`src/agents/analysis_agent.py`) is a self-contained, optional LLM analysis service that complements the deterministic extraction/comparison/decision pipeline without modifying it:

```
┌─────────────────────────┐     ┌──────────────────────┐     ┌─────────────────────┐
│ DocumentExtractionAgent │────▶│   ComparisonAgent    │────▶│    DecisionAgent    │
└────────────┬────────────┘     └──────────────────────┘     └──────────┬──────────┘
             │ (optional ExtractionResult                               │
             │  or raw text / markdown)                                 │
             ▼                                                          ▼
┌─────────────────────────┐                                  ┌─────────────────────┐
│  DocumentAnalysisAgent  │─────────────────────────────────▶│     AuditAgent      │
│  (src/llm/client.py)    │      log_analysis(analysis)      │  (logs/audit.jsonl) │
└─────────────────────────┘                                  └─────────────────────┘
```

- **Standalone or enriched**: `DocumentAnalysisAgent.analyze(document_id, content, document_type=None, extraction_result=None)` accepts raw document text or markdown directly. Passing an `ExtractionResult` from `DocumentExtractionAgent` enriches the prompt with extracted field values, page numbers, and OCR confidence scores so the LLM can highlight low-confidence or missing fields.
- **No pipeline coupling**: `DocumentExtractionAgent`, `ComparisonAgent`, and `DecisionAgent` remain completely unchanged.
- **Auditability**: Passing an `AuditAgent` instance to `DocumentAnalysisAgent` logs each analysis via `AuditAgent.log_analysis()` as an immutable `document_analysis` JSONL entry (`agent_name="DocumentAnalysisAgent"`).

## Configuration

Configure the OpenAI-compatible client (`src/llm/client.py`) using environment variables (see `.env.example`):

| Variable | Default | Description |
|----------|---------|-------------|
| `OPENAI_API_KEY` | *(required unless stub mode)* | Bearer token for the OpenAI-compatible `/chat/completions` endpoint |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | Base URL for any OpenAI-compatible API (OpenAI, Azure OpenAI proxy, vLLM, LiteLLM, etc.) |
| `OPENAI_MODEL` | `gpt-4o-mini` | Chat-completions model identifier |
| `LLM_STUB_MODE` | `false` | When `true`, returns a deterministic canned JSON analysis without making HTTP requests |

All values can also be passed explicitly to `LLMClient(...)`.

## Stub Mode

Enable offline, deterministic testing by setting `LLM_STUB_MODE=true` or initializing `LLMClient(stub_mode=True)`:

- No `OPENAI_API_KEY` is required and no network requests are made.
- Every call returns the same schema-valid JSON payload with `stub_mode=True` recorded on `DocumentAnalysis` and in `AuditAgent` metadata.

## Retry & Error Handling

### HTTP Client (`LLMClient`)
- **Retryable failures**: HTTP `429`, HTTP `5xx` (`500`, `502`, `503`, `504`, etc.), and `httpx.TimeoutException`.
- **Backoff policy**: Up to `max_retries` (default `3`) retries with exponential backoff starting at `base_delay` (default `1.0s`), doubling each attempt (`1s`, `2s`, `4s`) plus positive jitter (`0`–`25%` of base delay).
- **Fail fast**: Non-retryable `4xx` responses (e.g., `400`, `401`, `403`, `404`) raise `LLMRequestError` immediately without retrying.
- **Configuration errors**: Missing `OPENAI_API_KEY` when `stub_mode=False` raises `LLMConfigurationError`.

### Malformed JSON Recovery (`DocumentAnalysisAgent`)
- Responses are parsed and validated against the `DocumentAnalysis` contract (required keys, `FindingSeverity` enum values, snake_case `related_field`, and `confidence` in `[0.0, 1.0]`).
- On malformed JSON or schema validation failure, `DocumentAnalysisAgent` retries **once** with a corrective prompt containing the parse/validation error. If the retry also fails, it raises `AnalysisParseError`.

## Output JSON Contract

`DocumentAnalysis.to_dict()` and `DocumentAnalysis.to_json()` produce output conforming to `data/schemas/analysis_schema.json`:

```json
{
  "document_id": "doc-001",
  "summary": "Loan modification agreement lowers interest rate to 5.25%.",
  "key_findings": [
    {
      "title": "Interest rate reduction exceeds standard threshold",
      "description": "New interest rate of 5.25% differs from prior 6.75%.",
      "severity": "critical",
      "related_field": "new_interest_rate"
    }
  ],
  "risk_areas": [
    "Rate reduction requires secondary compliance sign-off"
  ],
  "action_items": [
    "Verify new_interest_rate against approved modification terms"
  ],
  "confidence": 0.92,
  "model": "gpt-4o-mini",
  "generated_at": "2026-04-01T12:00:00+00:00",
  "stub_mode": false
}
```

- `severity` values: `critical`, `major`, `minor`, `informational` (`FindingSeverity`).
- `related_field`: optional snake_case field name matching `DOCUMENT_FIELD_MAP` in `src/extractors/pdf_extractor.py` where applicable, or `null`.

## Usage Example

```python
from src.agents.analysis_agent import DocumentAnalysisAgent
from src.agents.audit_agent import AuditAgent
from src.llm.client import LLMClient
from src.models.document import DocumentType

client = LLMClient(stub_mode=True)
audit = AuditAgent(log_path="logs/audit.jsonl")
agent = DocumentAnalysisAgent(llm_client=client, audit_agent=audit)

analysis = agent.analyze(
    document_id="doc-001",
    content="Loan Modification Agreement for loan 1234567890...",
    document_type=DocumentType.LOAN_MODIFICATION,
)
print(analysis.to_json(indent=2))
```
