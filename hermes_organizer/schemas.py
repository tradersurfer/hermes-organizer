"""Pydantic schemas.

Every classification result is validated against these models before it is
written to a report or the audit log. Structured output, no free-form guesses.
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class VisualClassification(BaseModel):
    """Category assignment for one file."""

    category: str = Field(description="Top-level taxonomy category")
    subcategory: str = Field(description="Taxonomy subcategory, or Requires_Human_Review")
    confidence: float = Field(ge=0.0, le=1.0, description="0.0-1.0; < 0.60 goes to human review")
    signals: list[str] = Field(default_factory=list, description="Keyword/filename signals that fired")
    best_guess: str | None = Field(
        default=None,
        description="Top-scoring subcategory when confidence < 0.60 (review); None when classified or when nothing scored",
    )
    held_back: str | None = Field(
        default=None,
        description="Why a strong keyword match still went to review; None otherwise",
    )


class FileMetadata(BaseModel):
    """Drive/local metadata for one scanned file."""

    file_id: str = Field(description="Drive file id, or local path for local scans")
    original_name: str
    mime_type: str
    size_bytes: int | None = None
    modified_time: str | None = None
    source_folder_ids: list[str] | None = Field(default=None, description="Drive folders the file was in when scanned; None for a local file")
    content_hash: str | None = Field(default=None, description="SHA-256 of the file bytes, for duplicate detection")


class OrganizerResult(BaseModel):
    """Full per-file result: metadata + OCR + classification + proposal."""

    metadata: FileMetadata
    extracted_text: str = Field(
        default="",
        description="OCR text. Durable reports keep a short excerpt only.",
    )
    ocr_engine: str = Field(default="rapidocr-local", description="Which OCR engine produced the text")
    visual_classification: VisualClassification
    proposed_filename: str | None = Field(
        default=None, description="The original name when that is already clear; None when confidence < 0.60 (human review)"
    )
    target_folder_path: str = Field(description="e.g. /Finance/Receipts/2026/")
    target_folder_id: str | None = Field(default=None, description="Resolved later, when writes are enabled")
    date_from: str | None = Field(
        default=None,
        description="Where the date in the new name and the folder's year came from: 'text' (read in the file) or 'file' (when the file was saved); None for human review",
    )
    duplicate_of: str | None = Field(
        default=None,
        description="Original name of the first file with identical content, if this is a duplicate (flag only — never deleted or skipped)",
    )
    vision_used: bool = Field(
        default=False,
        description="True when the vision model improved this result; False for OCR-only results",
    )
    vision_skipped: str | None = Field(
        default=None,
        description="Why this file wanted a vision second opinion and did not get one (e.g. 'daily-limit', 'error'); None otherwise",
    )
    action: str = Field(default="propose", description="Always 'propose'; a scan never executes")


# Durable scan reports and HTML pages keep at most this many characters of
# OCR. Receipts and tax forms can hold card numbers and wages; the agent
# already sees this same short excerpt.
DURABLE_EXCERPT_CHARS = 160


def durable_excerpt(text: str) -> str:
    """A short OCR excerpt safe to keep in a report on disk."""
    text = text or ""
    if len(text) <= DURABLE_EXCERPT_CHARS:
        return text
    return text[:DURABLE_EXCERPT_CHARS] + "…"


def durable_result(result) -> dict:
    """``result.model_dump()`` with OCR cut to the durable excerpt."""
    data = result.model_dump() if hasattr(result, "model_dump") else dict(result)
    data["extracted_text"] = durable_excerpt(data.get("extracted_text") or "")
    return data

