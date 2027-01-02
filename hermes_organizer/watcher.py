"""Scan orchestration: list, read (OCR), classify, second-look, propose.

A scan only ever proposes. Nothing in this module renames or moves a
file; execution.py does that, after the owner's approval.

Repeated scans poll (watch_loop, or a Hermes scheduled job) rather than
use Drive's changes.watch webhook: the webhook needs a public HTTPS
address, which a laptop does not have, and its channels expire and must
be renewed. A poll that looks at new files only costs one listing.
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from datetime import datetime

from . import audit
from .classifier import classify, clean_text, is_unorganized
from .execution import DRIVE_FOLDER_MIME, resolve_folder
from .indexer import DriveIndexer, list_local_images
from .naming import (
    deduplicate_filenames,
    document_date,
    has_clear_name,
    propose_filename,
    review_proposal,
)
from .ocr import (
    SUPPORTED_IMAGE_EXTS,
    LocalOcr,
    VisionBridge,
    VisionDailyLimit,
    extract_text,
    render_pdf_page,
)
from .schemas import FileMetadata, OrganizerResult

# OCR text shorter than this gets a vision second look in auto mode.
_THIN_TEXT_CHARS = 120


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _duplicate_of(seen_hashes: dict[str, str], content_hash: str, name: str) -> str | None:
    """Flag only — duplicates are still classified normally, never skipped
    or deleted (read-only). Returns the FIRST file's name on a repeat hash."""
    first = seen_hashes.get(content_hash)
    if first is None:
        seen_hashes[content_hash] = name
        return None
    return first


def _deduplicate_proposals(
    results: list[OrganizerResult],
    existing: list[tuple[str | None, str]] | None = None,
) -> list[OrganizerResult]:
    """Append _2/_3/... to repeat (filename, folder) pairs in one scan,
    and to proposals colliding with files already in the target folder
    (``existing`` — read at scan time). Review results (no proposed
    filename) are untouched."""
    pairs = [(r.proposed_filename, r.target_folder_path) for r in results]
    fixed = deduplicate_filenames(pairs, existing=existing)
    return [
        r.model_copy(update={"proposed_filename": fn})
        if fn != r.proposed_filename else r
        for r, (fn, _folder) in zip(results, fixed)
    ]


def _existing_target_names(
    results: list[OrganizerResult],
    list_names,
    audit_log: str | None = None,
) -> list[tuple[str | None, str]]:
    """(filename, folder) pairs already present in the target folders.

    ``list_names(folder_path)`` returns the filenames in that folder,
    or None when the folder does not exist (nothing to collide with).
    One listing per distinct target folder; a listing failure falls
    back to no existing names for that folder — the scan continues
    and the executor's target-name-free check stays the backstop —
    and is audit-logged. Review results have no proposal and are
    skipped (their folder is never listed).
    """
    existing: list[tuple[str | None, str]] = []
    folders = {r.target_folder_path for r in results
               if r.proposed_filename is not None}
    for folder in sorted(folders):
        try:
            names = list_names(folder)
        except Exception as exc:  # noqa: BLE001 - listing must not kill the scan
            if audit_log:
                audit.log_skip(audit_log, "", folder,
                               f"target-list-error: {_short_reason(exc)}")
            continue
        if names is None:
            continue
        existing.extend((name, folder) for name in names)
    return existing


def _drive_target_names(indexer: DriveIndexer, root_folder_id: str = "root"):
    """list_names callable for Drive scans: resolve the taxonomy path
    with the executor's resolver (read-only — create=False never
    creates a folder) and list the folder's children. Returns None
    when the target folder does not exist yet."""
    def list_names(folder_path: str) -> list[str] | None:
        folder_id, _created, _would = resolve_folder(
            indexer, folder_path, root_folder_id, create=False
        )
        if folder_id is None:
            return None
        return [child["name"] for child in indexer.list_children(folder_id)]

    return list_names


def _local_target_names(base_dir: str):
    """list_names callable for local scans: the taxonomy path resolves
    under the scanned folder (e.g. <scan>/Work/Product Photos/2026/).
    A missing directory means nothing to collide with."""
    def list_names(folder_path: str) -> list[str] | None:
        target = os.path.join(base_dir, *[
            seg for seg in folder_path.strip("/").split("/") if seg
        ])
        if not os.path.isdir(target):
            return None
        return os.listdir(target)

    return list_names


def _working_copy_path(download_dir: str, f, used: dict[str, str]) -> str:
    """Where a Drive file's working copy goes: always inside
    ``download_dir``, and never on top of another file from this scan.

    A Drive name is free text chosen by whoever made the file. It can
    hold slashes or ``..``, and two files can share one.
    """
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', "_", f.name).strip(" .")
    if not name:
        name = "file"
    if used.setdefault(name.lower(), f.file_id) != f.file_id:
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", f.file_id)
        name = f"{safe_id}_{name}"
        used[name.lower()] = f.file_id
    return os.path.join(download_dir, name)


def _scan(files: list, fetch, list_names, *, audit_log, vision, vision_mode,
          on_progress, seen, on_skip) -> list[OrganizerResult]:
    """The loop both scans share. ``fetch(f)`` returns a local path."""
    if seen is not None:
        files = [f for f in files if seen.is_new(f)]
    ocr = LocalOcr()
    results: list[OrganizerResult] = []
    covered: list = []
    seen_hashes: dict[str, str] = {}
    vision_state = {"spent": False}
    for index, f in enumerate(files):
        if on_progress is not None:
            on_progress(index, len(files), f.name)
        try:
            path = fetch(f)
            f.content_hash = _sha256_file(path)
            ocr_result = extract_text(path, ocr)
        except Exception as exc:  # noqa: BLE001 - one bad file must not kill the batch
            if audit_log:
                audit.log_skip(audit_log, f.file_id, f.name,
                               f"scan-error: {_short_reason(exc)}")
            if on_skip is not None:
                on_skip(f.name, _short_reason(exc))
            continue
        duplicate_of = _duplicate_of(seen_hashes, f.content_hash, f.name)
        result = _build_result(f, ocr_result.text, ocr_result.engine, duplicate_of)
        result = _try_vision(f, path, result, ocr_result.text, vision,
                             vision_mode, audit_log, vision_state)
        results.append(result)
        covered.append(f)
    if on_progress is not None:
        on_progress(len(files), len(files), None)
    results = _deduplicate_proposals(
        results, _existing_target_names(results, list_names, audit_log),
    )
    if audit_log:
        for result in results:
            audit.log_proposal(audit_log, result.model_dump())
    if seen is not None:
        for f in covered:
            seen.mark(f)
    return results


def scan_local_folder(
    folder: str,
    audit_log: str | None = None,
    vision: VisionBridge | None = None,
    vision_mode: str = "auto",
    on_progress=None,
    seen=None,
    on_skip=None,
    limit: int | None = None,
    on_left_out=None,
    on_unsupported=None,
) -> list[OrganizerResult]:
    """One-shot scan of a local folder. Returns validated results.

    ``vision`` (a VisionBridge) is a second opinion only: in ``auto`` mode
    it runs only on files OCR leaves in review or with very thin OCR text;
    in ``always`` mode it runs on every file. It never changes the
    read-only boundary — results are still proposals.

    ``on_progress(done, total, name)`` reports each file as it starts.
    ``on_skip(name, reason)`` reports each file that could not be read:
    it is missing from the results, so the caller must say so.
    ``seen`` (a workspace.SeenFiles) limits the scan to files it has not
    covered; the caller saves it once the results are safely written.
    ``limit`` takes the newest files only; ``on_left_out(count)`` says how
    many that left for another scan. ``on_unsupported(name)`` reports each
    file of a type that is not read.
    """
    files = list_local_images(folder, on_unsupported)
    if seen is not None:
        files = [f for f in files if seen.is_new(f)]
    if limit is not None and len(files) > limit:
        if on_left_out is not None:
            on_left_out(len(files) - limit)
        files = sorted(files, key=lambda f: f.modified_time or "",
                       reverse=True)[:limit]
    return _scan(
        files, lambda f: f.file_id,
        _local_target_names(folder), audit_log=audit_log, vision=vision,
        vision_mode=vision_mode, on_progress=on_progress, seen=seen,
        on_skip=on_skip,
    )


def scan_drive_sample(indexer: DriveIndexer, download_dir: str,
                      limit: int = 10, audit_log: str | None = None,
                      vision: VisionBridge | None = None,
                      vision_mode: str = "auto",
                      folder_id: str | None = None,
                      root_folder_id: str | None = None,
                      on_progress=None, seen=None, on_skip=None,
                      on_left_out=None,
                      on_unsupported=None) -> list[OrganizerResult]:
    """One-shot read-only Drive scan: list images, download working copies,
    classify. Originals are never touched. With ``folder_id`` set, only
    images directly inside that folder are listed; otherwise the
    unorganized sweep (IMG_ / Screenshot / scan_ names) runs.
    ``vision``, ``vision_mode``, ``on_progress``, ``on_skip``, ``seen``,
    ``on_left_out`` and ``on_unsupported`` behave as in scan_local_folder.

    Target folders are resolved from ``root_folder_id``: unless given, the
    scanned folder, or My Drive for the sweep. They are listed read-only, so a proposal colliding with a file
    already in its destination gets its _2/_3/... suffix at proposal
    time; a target folder that does not exist yet has nothing to
    collide with.
    """
    # With ``seen``, the limit applies to new files: capping the listing
    # first would keep returning the same already-covered files.
    # The same when the caller wants to know how many the limit left out.
    count_all = seen is not None or (
        folder_id is not None and on_left_out is not None)
    list_limit = None if count_all else limit
    if folder_id is not None:
        files = indexer.list_folder_images(folder_id, limit=list_limit)
    else:
        files = indexer.list_unorganized(limit=list_limit)
    if on_unsupported is not None:
        files = _report_unsupported(indexer, folder_id, files,
                                    on_unsupported, audit_log)
    if seen is not None:
        files = [f for f in files if seen.is_new(f)]
    if len(files) > limit:
        if on_left_out is not None:
            on_left_out(len(files) - limit)
        files = files[:limit]
    used_names: dict[str, str] = {}
    return _scan(
        files,
        lambda f: indexer.download(
            f.file_id, _working_copy_path(download_dir, f, used_names)),
        _drive_target_names(indexer, root_folder_id or folder_id or "root"),
        audit_log=audit_log,
        vision=vision, vision_mode=vision_mode, on_progress=on_progress,
        seen=seen, on_skip=on_skip,
    )


def _report_unsupported(indexer, folder_id: str | None, files: list,
                        on_unsupported, audit_log: str | None) -> list:
    """Name the Drive files a scan does not read; return the ones it does.

    Drive lists some pictures this tool cannot open (AVIF, HEIC, GIF), and
    leaves everything that is not a picture out of the listing.
    """
    readable = []
    for f in files:
        if os.path.splitext(f.name)[1].lower() in SUPPORTED_IMAGE_EXTS:
            readable.append(f)
        else:
            on_unsupported(f.name)
    if folder_id is not None:
        listed = {f.file_id for f in files}
        try:
            children = indexer.list_children(folder_id)
        except Exception as exc:  # noqa: BLE001 - counting must not kill the scan
            if audit_log:
                audit.log_skip(audit_log, "", folder_id,
                               f"folder-list-error: {_short_reason(exc)}")
            return readable
        for child in children:
            if child["id"] in listed:
                continue
            if child.get("mimeType") == DRIVE_FOLDER_MIME:
                on_unsupported(f"{child['name']}/ (subfolder)")
            else:
                on_unsupported(child["name"])
    return readable


def _short_reason(exc: Exception) -> str:
    """One short, single-line reason for the audit log (never key material)."""
    return str(exc).splitlines()[0][:120] if str(exc) else exc.__class__.__name__


def _try_vision(f, path: str, result: OrganizerResult, ocr_text: str,
                vision: VisionBridge | None, vision_mode: str,
                audit_log: str | None,
                state: dict | None = None) -> OrganizerResult:
    """Second opinion from the vision bridge. Keeps the vision-assisted
    result only when it improves the OCR-only one (classified, or higher
    confidence); otherwise the OCR-only result stands. Vision errors are
    logged as skips and never kill the batch.

    When the provider's daily allowance runs out mid-batch, the scan
    finishes on OCR alone and stops calling the provider: retrying cannot
    help before the reset. Every file that missed its second look is
    marked ``vision_skipped="daily-limit"`` so the summary and the page
    can say so. ``state`` carries that across the files of one scan.

    A PDF is looked at through its first page, when it can be rendered.
    """
    if vision is None or not vision.available():
        return result
    ext = os.path.splitext(path)[1].lower()
    if ext not in SUPPORTED_IMAGE_EXTS and ext != ".pdf":
        return result
    needs_vision = (
        vision_mode == "always"
        or result.visual_classification.subcategory == "Requires_Human_Review"
        or len(ocr_text) < _THIN_TEXT_CHARS
    )
    if not needs_vision:
        return result
    state = state if state is not None else {"spent": False}

    def skipped(why: str, detail: str) -> OrganizerResult:
        if audit_log:
            audit.log_skip(audit_log, f.file_id, f.name,
                           f"vision-error: {detail}")
        return result.model_copy(update={"vision_skipped": why})

    if state["spent"]:
        return skipped("daily-limit", "daily allowance already spent")
    image_path, rendered = path, None
    if ext == ".pdf":
        rendered = render_pdf_page(path)
        if rendered is None:
            return result
        image_path = rendered
    try:
        vision_result = vision.extract(image_path)
    except VisionDailyLimit as exc:
        state["spent"] = True
        return skipped("daily-limit", _short_reason(exc))
    except Exception as exc:  # noqa: BLE001 - vision must never kill a batch
        return skipped("error", _short_reason(exc))
    finally:
        if rendered is not None:
            try:
                os.unlink(rendered)
            except OSError:
                pass
    combined = (ocr_text + "\n" + vision_result.text) if ocr_text.strip() else vision_result.text
    # engine_label names the provider/model cleanly (e.g.
    # cloudflare-llama-3.2-11b-vision); stubs without it fall back to
    # .model, which is what the Gemini bridge has always used.
    engine_label = getattr(vision, "engine_label", vision.model)
    engine = (
        f"rapidocr-local+{engine_label}" if ocr_text.strip() else engine_label
    )
    new_result = _build_result(
        f, combined, engine, result.duplicate_of, vision_used=True)
    old = result.visual_classification
    new = new_result.visual_classification
    # Better = newly classified out of review, or higher confidence.
    # (A newly-classified result always has confidence >= 0.60, above any
    # review result, so the confidence comparison alone implements both.)
    kept = new.confidence > old.confidence
    if audit_log:
        audit.log_vision(audit_log, f.file_id, f.name, kept,
                         old.confidence, new.confidence, engine)
    if kept:
        return new_result
    return result


def _build_result(f, text: str, engine: str,
                  duplicate_of: str | None = None,
                  vision_used: bool = False) -> OrganizerResult:
    """Classify + propose for one file. No audit logging here — the scan
    loops log the FINAL result once, after the vision second opinion."""
    cleaned = clean_text(text)
    # Pass the RAW text to classify(): it builds its own split variant and
    # matches against both, so the split only ever adds signal (e.g. the raw
    # "TransUnion" still matches "transunion" while the split "Your Credit
    # Scores" matches "credit score"). `cleaned` stays the stored text and
    # the naming input — it reads better that way.
    classification = classify(f.name, text)
    meta = FileMetadata(
        file_id=f.file_id, original_name=f.name, mime_type=f.mime_type,
        size_bytes=f.size_bytes, modified_time=f.modified_time,
        content_hash=getattr(f, "content_hash", None),
        source_folder_ids=sorted(getattr(f, "parents", None) or []) or None,
    )
    if classification.subcategory == "Requires_Human_Review":
        proposed, folder = review_proposal(f.name)
        date_from = None
    else:
        mtime = None
        if f.modified_time:
            try:
                # The day it was where the user is, not in UTC.
                mtime = datetime.fromisoformat(
                    f.modified_time.replace("Z", "+00:00")).astimezone()
            except ValueError:
                mtime = None
        proposed, folder = propose_filename(f.name, classification.subcategory, cleaned, mtime)
        if has_clear_name(f.name):
            proposed = f.name  # only the folder is a suggestion
        date_from = "text" if document_date(cleaned) else "file"
    return OrganizerResult(
        metadata=meta, extracted_text=cleaned, ocr_engine=engine,
        visual_classification=classification,
        proposed_filename=proposed, target_folder_path=folder,
        date_from=date_from, duplicate_of=duplicate_of,
        vision_used=vision_used, action="propose",
    )


def _classify_file(f, text: str, engine: str, audit_log: str | None,
                   duplicate_of: str | None = None) -> OrganizerResult:
    """Backward-compatible wrapper: build the result and log the proposal."""
    result = _build_result(f, text, engine, duplicate_of)
    if audit_log:
        audit.log_proposal(audit_log, result.model_dump())
    return result


def watch_loop(scan_once, poll_seconds: float = 3600, *,
               max_polls: int | None = None, should_stop=None,
               on_error=None, sleep=time.sleep) -> int:
    """Call ``scan_once()`` every ``poll_seconds``. Returns the poll count.

    ``scan_once`` proposes; this loop has no way to approve or execute.
    A failed poll is reported to ``on_error`` and the loop goes on: one
    lost connection must not end an overnight watch. Stops after
    ``max_polls``, or when ``should_stop()`` is true.
    """
    if poll_seconds < 1:
        raise ValueError("poll_seconds must be at least 1")
    polls = 0
    while max_polls is None or polls < max_polls:
        if should_stop is not None and should_stop():
            break
        try:
            scan_once()
        except Exception as exc:  # noqa: BLE001 - reported, then retried
            if on_error is not None:
                on_error(exc)
        polls += 1
        if max_polls is None or polls < max_polls:
            sleep(poll_seconds)
    return polls


def filter_unorganized(files: list) -> list:
    """Handoff filter step, extracted for tests."""
    return [f for f in files if is_unorganized(f.name, f.parents)]
