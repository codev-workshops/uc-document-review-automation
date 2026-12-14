const CONFIDENCE_THRESHOLD = 0.95;

let currentDocumentId = null;
let currentSummaryId = null;

const els = {
  select: document.getElementById("document-select"),
  idInput: document.getElementById("document-id-input"),
  loadBtn: document.getElementById("load-btn"),
  alertBanner: document.getElementById("alert-banner"),
  summaryForm: document.getElementById("summary-form"),
  uploadDocId: document.getElementById("upload-doc-id"),
  uploadDocType: document.getElementById("upload-doc-type"),
  uploadFile: document.getElementById("upload-file"),
  generateBtn: document.getElementById("generate-btn"),
  emptyState: document.getElementById("empty-state"),
  docView: document.getElementById("document-view"),
  docTitle: document.getElementById("doc-title"),
  docMeta: document.getElementById("doc-meta"),
  docBadges: document.getElementById("doc-badges"),
  summaryBadges: document.getElementById("summary-badges"),
  summaryEmpty: document.getElementById("summary-empty"),
  summaryContent: document.getElementById("summary-content"),
  summaryText: document.getElementById("summary-text"),
  summaryMeta: document.getElementById("summary-meta"),
  approvalPanel: document.getElementById("approval-panel"),
  reviewerName: document.getElementById("reviewer-name"),
  rejectionReason: document.getElementById("rejection-reason"),
  approveBtn: document.getElementById("approve-btn"),
  rejectBtn: document.getElementById("reject-btn"),
  findingsList: document.getElementById("key-findings-list"),
  extractionStatusBadge: document.getElementById("extraction-status-badge"),
  extractionEmpty: document.getElementById("extraction-empty"),
  extractionTableWrap: document.getElementById("extraction-table-wrap"),
  extractionTbody: document.getElementById("extraction-tbody"),
  reviewBadges: document.getElementById("review-badges"),
  reviewEmpty: document.getElementById("review-empty"),
  reviewContent: document.getElementById("review-content"),
  reviewMeta: document.getElementById("review-meta"),
  comparisonTbody: document.getElementById("comparison-tbody"),
};

function showAlert(message, type = "error") {
  els.alertBanner.textContent = message;
  els.alertBanner.className = `alert alert-${type}`;
}

function clearAlert() {
  els.alertBanner.className = "alert hidden";
  els.alertBanner.textContent = "";
}

function formatPercent(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "N/A";
  return `${(Number(val) * 100).toFixed(1)}%`;
}

function makeBadge(text, variant) {
  const span = document.createElement("span");
  span.className = `badge badge-${variant}`;
  span.textContent = text;
  return span;
}

function confidenceVariant(score) {
  if (score >= CONFIDENCE_THRESHOLD) return "success";
  if (score >= 0.8) return "warning";
  return "danger";
}

function statusVariant(status) {
  if (status === "approved" || status === "auto_approved" || status === "completed") return "success";
  if (status === "pending_approval" || status === "manual_review") return "warning";
  if (status === "rejected" || status === "failed") return "danger";
  return "info";
}

function severityVariant(severity) {
  if (severity === "critical") return "danger";
  if (severity === "warning") return "warning";
  return "info";
}

async function refreshDocumentList() {
  try {
    const res = await fetch("/documents");
    if (!res.ok) return;
    const docs = await res.json();
    els.select.innerHTML = '<option value="">Select a document...</option>';
    docs.forEach((doc) => {
      const opt = document.createElement("option");
      opt.value = doc.document_id;
      const statusSuffix = doc.summary_status ? ` [${doc.summary_status}]` : "";
      opt.textContent = `${doc.document_id} — ${doc.filename}${statusSuffix}`;
      if (doc.document_id === currentDocumentId) opt.selected = true;
      els.select.appendChild(opt);
    });
  } catch (err) {
    console.error("Failed to list documents:", err);
  }
}

async function loadDocument(documentId) {
  clearAlert();
  if (!documentId) {
    showAlert("Enter a document ID to load.");
    return;
  }
  try {
    const res = await fetch(`/documents/${encodeURIComponent(documentId)}`);
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      showAlert(body.detail || `Failed to load document '${documentId}'`);
      return;
    }
    const data = await res.json();
    currentDocumentId = data.document_id;
    els.idInput.value = data.document_id;
    els.uploadDocId.value = data.document_id;
    renderDocument(data);
    await refreshDocumentList();
  } catch (err) {
    showAlert(`Network error loading document: ${err.message}`);
  }
}

function renderDocument(data) {
  els.emptyState.classList.add("hidden");
  els.docView.classList.remove("hidden");

  els.docTitle.textContent = `${data.document_id} — ${data.filename}`;
  els.docMeta.textContent = `Type: ${data.document_type} | MIME: ${data.mime_type} | Uploaded: ${data.upload_timestamp || "N/A"}`;

  els.docBadges.innerHTML = "";
  els.docBadges.appendChild(makeBadge(data.document_type, "info"));

  renderSummary(data.summary);
  renderExtraction(data.extraction_result);
  renderReview(data.review_result);
}

function renderSummary(summary) {
  els.summaryBadges.innerHTML = "";
  els.findingsList.innerHTML = "";
  currentSummaryId = summary ? summary.summary_id : null;

  if (!summary) {
    els.summaryEmpty.classList.remove("hidden");
    els.summaryContent.classList.add("hidden");
    return;
  }

  els.summaryEmpty.classList.add("hidden");
  els.summaryContent.classList.remove("hidden");

  els.summaryBadges.appendChild(
    makeBadge(`Confidence: ${formatPercent(summary.confidence)}`, confidenceVariant(summary.confidence))
  );
  els.summaryBadges.appendChild(
    makeBadge(`Status: ${summary.status}`, statusVariant(summary.status))
  );

  els.summaryText.textContent = summary.summary;

  const metaParts = [
    `Summary ID: ${summary.summary_id}`,
    `Model: ${summary.model}`,
    `Generated: ${summary.generated_at || "N/A"}`,
  ];
  if (summary.extraction_confidence !== null && summary.extraction_confidence !== undefined) {
    metaParts.push(`Extraction Confidence: ${formatPercent(summary.extraction_confidence)}`);
  }
  if (summary.approved_by) {
    metaParts.push(`Reviewed by: ${summary.approved_by} (${summary.approved_at || ""})`);
  }
  if (summary.rejection_reason) {
    metaParts.push(`Reason: ${summary.rejection_reason}`);
  }
  els.summaryMeta.textContent = metaParts.join(" | ");

  if (summary.status === "pending_approval") {
    els.approvalPanel.classList.remove("hidden");
  } else {
    els.approvalPanel.classList.add("hidden");
  }

  const findings = summary.key_findings || [];
  if (findings.length === 0) {
    const li = document.createElement("li");
    li.className = "muted small";
    li.textContent = "No key findings reported.";
    els.findingsList.appendChild(li);
  } else {
    findings.forEach((item) => {
      const li = document.createElement("li");
      li.className = "finding-item";
      li.appendChild(makeBadge(item.severity, severityVariant(item.severity)));

      const body = document.createElement("div");
      const text = document.createElement("div");
      text.textContent = item.finding;
      body.appendChild(text);

      if (item.related_field) {
        const fieldEl = document.createElement("div");
        fieldEl.className = "finding-field";
        fieldEl.textContent = `Field: ${item.related_field}`;
        body.appendChild(fieldEl);
      }
      li.appendChild(body);
      els.findingsList.appendChild(li);
    });
  }
}

function renderExtraction(extraction) {
  els.extractionStatusBadge.innerHTML = "";
  els.extractionTbody.innerHTML = "";

  if (!extraction) {
    els.extractionEmpty.classList.remove("hidden");
    els.extractionTableWrap.classList.add("hidden");
    return;
  }

  els.extractionStatusBadge.appendChild(
    makeBadge(extraction.status, statusVariant(extraction.status))
  );

  const fields = extraction.fields || [];
  if (fields.length === 0) {
    els.extractionEmpty.classList.remove("hidden");
    els.extractionEmpty.textContent = "Extraction completed with 0 fields.";
    els.extractionTableWrap.classList.add("hidden");
    return;
  }

  els.extractionEmpty.classList.add("hidden");
  els.extractionTableWrap.classList.remove("hidden");

  fields.forEach((f) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><code></code></td>
      <td></td>
      <td></td>
      <td></td>
    `;
    tr.children[0].querySelector("code").textContent = f.field_name;
    tr.children[1].textContent = f.field_value || "—";
    tr.children[2].appendChild(
      makeBadge(formatPercent(f.confidence), confidenceVariant(f.confidence))
    );
    tr.children[3].textContent = String(f.page_number ?? 1);
    els.extractionTbody.appendChild(tr);
  });
}

function renderReview(review) {
  els.reviewBadges.innerHTML = "";
  els.comparisonTbody.innerHTML = "";

  if (!review) {
    els.reviewEmpty.classList.remove("hidden");
    els.reviewContent.classList.add("hidden");
    return;
  }

  els.reviewEmpty.classList.add("hidden");
  els.reviewContent.classList.remove("hidden");

  els.reviewBadges.appendChild(
    makeBadge(review.decision, statusVariant(review.decision))
  );
  els.reviewBadges.appendChild(
    makeBadge(`Confidence: ${formatPercent(review.overall_confidence)}`, confidenceVariant(review.overall_confidence))
  );

  const metaParts = [
    `Review ID: ${review.review_id}`,
    `Loan: ${review.loan_number}`,
    `Correction: ${review.correction_id}`,
  ];
  if (review.escalation_reason) {
    metaParts.push(`Escalation: ${review.escalation_reason}`);
  }
  els.reviewMeta.textContent = metaParts.join(" | ");

  (review.field_comparisons || []).forEach((fc) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><code></code></td>
      <td></td>
      <td></td>
      <td></td>
      <td></td>
    `;
    tr.children[0].querySelector("code").textContent = fc.field_name;
    tr.children[1].textContent = fc.document_value;
    tr.children[2].textContent = fc.record_value;
    if (fc.is_match) {
      tr.children[3].appendChild(makeBadge("Match", "success"));
    } else {
      tr.children[3].appendChild(
        makeBadge(fc.mismatch_severity || "Mismatch", severityVariant(fc.mismatch_severity || "warning"))
      );
    }
    tr.children[4].textContent = formatPercent(fc.similarity_score);
    els.comparisonTbody.appendChild(tr);
  });
}

els.loadBtn.addEventListener("click", () => {
  loadDocument(els.idInput.value.trim());
});

els.select.addEventListener("change", () => {
  if (els.select.value) {
    loadDocument(els.select.value);
  }
});

els.summaryForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  clearAlert();
  const docId = els.uploadDocId.value.trim();
  if (!docId) {
    showAlert("Document ID is required.");
    return;
  }

  const formData = new FormData();
  formData.append("document_type", els.uploadDocType.value);
  if (els.uploadFile.files.length > 0) {
    formData.append("file", els.uploadFile.files[0]);
  }

  els.generateBtn.disabled = true;
  els.generateBtn.textContent = "Generating...";
  try {
    const res = await fetch(`/documents/${encodeURIComponent(docId)}/summary`, {
      method: "POST",
      body: formData,
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      showAlert(body.detail || "Failed to generate summary.");
      return;
    }
    showAlert(`Summary generated (${body.status}).`, "success");
    await loadDocument(docId);
  } catch (err) {
    showAlert(`Error generating summary: ${err.message}`);
  } finally {
    els.generateBtn.disabled = false;
    els.generateBtn.textContent = "Run Extraction & Summarize";
  }
});

els.approveBtn.addEventListener("click", async () => {
  if (!currentSummaryId) return;
  clearAlert();
  const reviewer = els.reviewerName.value.trim() || "human_reviewer";
  try {
    const res = await fetch(`/summaries/${encodeURIComponent(currentSummaryId)}/approve`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ approved_by: reviewer }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      showAlert(body.detail || "Failed to approve summary.");
      return;
    }
    showAlert(`Summary ${currentSummaryId} approved by ${reviewer}.`, "success");
    await loadDocument(currentDocumentId);
  } catch (err) {
    showAlert(`Error approving summary: ${err.message}`);
  }
});

els.rejectBtn.addEventListener("click", async () => {
  if (!currentSummaryId) return;
  clearAlert();
  const reviewer = els.reviewerName.value.trim() || "human_reviewer";
  const reason = els.rejectionReason.value.trim() || null;
  try {
    const res = await fetch(`/summaries/${encodeURIComponent(currentSummaryId)}/reject`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rejected_by: reviewer, reason }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      showAlert(body.detail || "Failed to reject summary.");
      return;
    }
    showAlert(`Summary ${currentSummaryId} rejected by ${reviewer}.`, "success");
    await loadDocument(currentDocumentId);
  } catch (err) {
    showAlert(`Error rejecting summary: ${err.message}`);
  }
});

refreshDocumentList();
