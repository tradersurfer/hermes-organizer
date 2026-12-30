"""Tool schemas — what the LLM sees. Hermes Organizer plugin.

Each schema's description states the tool's gate in plain language,
so the model cannot mistake a dry-run for an execution or an approval
for a guess. No business data is shipped in this plugin; folders,
file IDs, and approvals all come from the user at runtime.
"""

ORGANIZER_SCAN = {
    "name": "organizer_scan",
    "description": (
        "Use when the user wants to clean up, organize, sort or rename "
        "messy files: screenshots, photos, receipts, scans, PDFs in "
        "Downloads or another folder, or in Google Drive. Typed or "
        "spoken, plain words are enough. Scans the folder and proposes "
        "changes: OCR/vision-classify each image and propose a taxonomy "
        "folder, and a new filename when the old one is not clear. READ-ONLY — nothing is renamed, "
        "moved, or deleted. Use 'folder' for a local path or "
        "'drive_folder_id' for Drive. Vision is a second opinion only; "
        "with no credentials the scan runs OCR-only. Leave 'report_path' "
        "and 'proposals_path' out to save both where the Organizer page "
        "shows them; the result says where. If the result has a "
        "'warning', tell the user. Scan only the folder the user named, "
        "never copies of it, and never rename, move or delete their files "
        "with another tool instead."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "folder": {"type": "string", "description": "A folder on the computer Hermes runs on (a hosted Hermes cannot open folders on the user's own computer): 'Downloads', 'Desktop', 'Documents', 'Pictures', or a full path."},
            "drive_folder_id": {"type": "string", "description": "Drive folder ID to scan (read-only list + download working copies)."},
            "download_dir": {"type": "string", "description": "Folder name inside the Organizer's data folder to keep Drive working copies in (Drive scans only). Left out, they are removed after the scan."},
            "limit": {"type": "integer", "description": "Max files. Drive: default 10. A folder on this computer: all, or the newest this many."},
            "vision": {"type": "string", "description": "'off' (OCR only), 'auto' (review/thin-text files only, default), or 'always'. Vision runs only when the user turned it on in the plugin's settings; this can turn it down, never on."},
            "only_new": {"type": "boolean", "description": "True = skip files an earlier only_new scan already covered and that have not changed. For repeated or scheduled scans."},
            "report_path": {"type": "string", "description": "Optional path to write the scan JSON report."},
            "proposals_path": {"type": "string", "description": "Optional path to write the proposals file."},
            "audit_log": {"type": "string", "description": "Optional JSONL audit log path."},
        },
    },
}

ORGANIZER_PROPOSE = {
    "name": "organizer_propose",
    "description": (
        "Turn a scan report into a proposals file: one entry per file "
        "with a proposal_hash binding the file ID to its proposed "
        "filename and folder, all approved: false. Nothing is approved "
        "here — that is organizer_approve's job, after the user's yes."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "scan_report": {"type": "string", "description": "Scan JSON path from organizer_scan."},
            "proposals_path": {"type": "string", "description": "Path to write the proposals file."},
        },
        "required": ["scan_report", "proposals_path"],
    },
}

ORGANIZER_APPROVE = {
    "name": "organizer_approve",
    "description": (
        "Record the user's approval for exact proposal entries. Call "
        "this ONLY after the user approved the exact items in this "
        "conversation, with their exact proposed names and destination "
        "folder. It records that approval — it never invents one. "
        "Entries not listed stay approved: false. Human-review entries "
        "and unknown file IDs are refused and no approvals file is "
        "written. When the user approves only some of the files, also "
        "pass batch_proposals_path and use the returned proposals_path "
        "for organizer_execute: a run needs every proposal in its file "
        "approved."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "proposals_path": {"type": "string", "description": "Proposals file path."},
            "approvals_path": {"type": "string", "description": "Path to write the approvals file."},
            "batch_proposals_path": {"type": "string", "description": "For a partial approval: new file to hold only the approved proposals. Must differ from proposals_path."},
            "approved_file_ids": {"type": "array", "items": {"type": "string"}, "description": "File IDs the user approved, exactly as listed in the proposals file. Approval is always explicit per file ID — there is no approve-all."},
            "note": {"type": "string", "description": "Short note recorded with the approval (e.g. what the user said)."},
        },
        "required": ["proposals_path", "approvals_path", "approved_file_ids"],
    },
}

ORGANIZER_EXECUTE = {
    "name": "organizer_execute",
    "description": (
        "Dry-run the approved plan by default: shows exactly what "
        "would be renamed and moved, with zero writes. Works on Google "
        "Drive or on the scanned folder on this computer, whichever the "
        "proposals came from. Pass "
        "execute: true ONLY after the user approved the exact plan — "
        "the run refuses unless every actionable proposal is approved "
        "with a matching proposal_hash and its target name is free in "
        "the target folder. Nothing is ever deleted; every change is "
        "written to the execution log and then verified live."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "proposals_path": {"type": "string", "description": "Proposals file path."},
            "approvals_path": {"type": "string", "description": "Approvals file path."},
            "log_path": {"type": "string", "description": "Execution log path (default: the log for this place in the Organizer data folder)."},
            "execute": {"type": "boolean", "description": "False (default) = dry-run only. True = perform the renames + moves for real, after the user's approval."},
            "root_folder_id": {"type": "string", "description": "Only when the user names another place: the Drive folder ID to make the new folders in, or 'root' for the top of My Drive. Left out, they go inside the folder that was scanned."},
        },
        "required": ["proposals_path", "approvals_path"],
    },
}

ORGANIZER_VERIFY = {
    "name": "organizer_verify",
    "description": (
        "Look again at every file in an execution log and "
        "confirm its name and parents match what was executed. "
        "Read-only. Success is verified, never assumed."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "log_path": {"type": "string", "description": "Execution log path (JSONL)."},
        },
        "required": ["log_path"],
    },
}

ORGANIZER_ROLLBACK = {
    "name": "organizer_rollback",
    "description": (
        "Undo: put files back where they were and under their old names, "
        "from an execution log. "
        "Dry-run by default (shows what would be restored, zero "
        "writes). Pass execute: true to perform the restores. Never "
        "deletes anything; a missing file is reported and "
        "skipped."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "log_path": {"type": "string", "description": "Execution log path (JSONL)."},
            "execute": {"type": "boolean", "description": "False (default) = dry-run only. True = perform the restores."},
        },
        "required": ["log_path"],
    },
}

ORGANIZER_REPORT = {
    "name": "organizer_report",
    "description": (
        "Render one or more scan JSON reports as a single "
        "self-contained HTML page with thumbnails, categories, "
        "confidences, and proposed renames."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "scan_report": {"type": "string", "description": "Scan JSON path from organizer_scan."},
            "image_dir": {"type": "string", "description": "Folder holding the scanned images, for thumbnails."},
            "out_path": {"type": "string", "description": "HTML report path to write."},
        },
        "required": ["scan_report", "out_path"],
    },
}
