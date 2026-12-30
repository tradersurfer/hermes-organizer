#!/usr/bin/env python3
"""CLI: read-only scan of a local folder (or a small Drive sample) -> report.

Usage:
  python run_scan.py --dir samples/drive --report sample_reports/scan.json
  python run_scan.py --drive --limit 10 --download-dir samples/drive --report sample_reports/drive-scan.json
  python run_scan.py --folder <drive_folder_id> --watch 3600 --proposals sample_reports/proposals.json

Writes a JSON report + a readable summary to stdout. Proposes only — never
renames, moves, or deletes anything.
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from hermes_organizer import local_drive, settings, workspace  # noqa: E402
from hermes_organizer.indexer import DriveIndexer  # noqa: E402
from hermes_organizer.ocr import VisionBridge  # noqa: E402
from hermes_organizer.proposals import write_proposals  # noqa: E402
from hermes_organizer.report import build_image_lookup, render_html  # noqa: E402
from hermes_organizer.schemas import durable_result  # noqa: E402
from hermes_organizer.watcher import (  # noqa: E402
    scan_drive_sample,
    scan_local_folder,
    watch_loop,
)


def main() -> int:
    ap = argparse.ArgumentParser(description="Hermes Organizer — read-only scan")
    ap.add_argument("--dir", default=None,
                    help="Local folder to scan. Required unless --drive or --folder is set.")
    ap.add_argument("--drive", action="store_true", help="Scan Drive (read-only list + download)")
    ap.add_argument("--folder", default=None, help="Drive folder ID to scan (implies --drive); only images directly inside it")
    ap.add_argument("--limit", type=int, default=10, help="Max Drive files (default 10)")
    ap.add_argument("--download-dir", default="samples/drive", help="Where Drive working copies go")
    ap.add_argument("--report", default="sample_reports/scan.json", help="JSON report path")
    ap.add_argument("--proposals", default=None, help="Also write a proposals file (JSON) for run_execute.py approval flow")
    ap.add_argument("--html", default=None, help="Also write a visual HTML report to this path")
    ap.add_argument("--audit-log", default="audit_log.jsonl", help="JSONL audit log path")
    ap.add_argument("--vision", default="auto", choices=["off", "auto", "always"],
                    help="Vision second opinion: off (OCR only), auto (review / thin-text files only), always (every image). Needs VISION_PROVIDER set to cloudflare or gemini; without it every scan is OCR only. Default: auto.")
    ap.add_argument("--only-new", action="store_true",
                    help="Skip files an earlier --only-new scan covered and that have not changed")
    ap.add_argument("--watch", type=int, default=None, metavar="SECONDS",
                    help="Keep scanning for new files at this interval (proposals only; never renames)")
    ap.add_argument("--verbose", action="store_true",
                    help="Print a short excerpt of the text read from each file")
    args = ap.parse_args()

    if not args.drive and not args.folder and not args.dir:
        print("No folder given. Pass --dir with the folder to scan, "
              "for example: python run_scan.py --dir ~/Downloads",
              file=sys.stderr)
        return 2

    vision = _vision(args)
    if args.watch:
        return _watch(args, vision)
    return _scan_once(args, vision)


def _vision(args) -> VisionBridge | None:
    """The vision bridge, or None for a scan that uses OCR alone.

    Two switches have to agree: ``--vision`` is not ``off``, and
    VISION_PROVIDER names a provider. It names none by default, so a plain
    scan sends nothing anywhere. A setting that cannot be used never stops
    a scan. Prints one line saying which it is, and never a key.
    """
    if args.vision == "off":
        print("Vision: off (OCR only — nothing is sent anywhere)")
        return None
    if settings.vision_provider() == "off":
        args.vision = "off"
        print("Vision: off (OCR only — nothing is sent anywhere). To turn it "
              "on, set VISION_PROVIDER to cloudflare or gemini.")
        return None
    try:
        vision = VisionBridge()
    except ValueError as exc:
        args.vision = "off"
        print(f"Vision: off (OCR only — {exc})")
        return None
    if vision.available():
        print(f"Vision: {args.vision} ({vision.provider}, model {vision.model})")
    else:
        names = ("CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID"
                 if vision.provider == "cloudflare" else "GEMINI_API_KEY")
        print(f"Vision: {args.vision} (no {vision.provider} credentials "
              f"found — OCR only; set {names} to enable)")
    return vision


def _watch(args, vision) -> int:
    """Scan for new files every ``--watch`` seconds until Ctrl-C."""
    print(f"Watching for new files every {args.watch}s. Ctrl-C stops. "
          "Nothing is renamed: each round only writes proposals.")
    try:
        watch_loop(
            lambda: _scan_once(args, vision, only_new=True), args.watch,
            on_error=lambda exc: print(f"WARNING: this round failed ({exc}); "
                                       "trying again next round."),
        )
    except KeyboardInterrupt:
        print("Stopped.")
    return 0


def _stamped(path: str) -> str:
    """proposals.json -> proposals-<timestamp>.json, so a later round never
    replaces proposals that are still waiting for approval."""
    root, ext = os.path.splitext(path)
    return f"{root}-{workspace.stamp()}{ext}"


def _folder_error(path: str) -> str | None:
    if not path:
        return ("No folder given. Pass --dir with the folder to scan, "
                "for example: python run_scan.py --dir ~/Downloads")
    if not os.path.exists(path):
        return (f"The folder {path!r} was not found. Pass --dir with a "
                "folder that exists, for example: "
                "python run_scan.py --dir ~/Downloads")
    if not os.path.isdir(path):
        return (f"{path!r} is not a folder. Pass --dir with a folder, "
                "for example: python run_scan.py --dir ~/Downloads")
    plugin = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "hermes-plugin")
    private = workspace.private_scan_reason(
        path, plugin if os.path.isdir(plugin) else None)
    if private:
        return (f"{path!r} cannot be scanned: {private}. Pass --dir with "
                "a folder of your files, for example: "
                "python run_scan.py --dir ~/Downloads")
    return None


def _scan_once(args, vision, only_new: bool = False) -> int:
    skipped: list[tuple[str, str]] = []
    not_read: list[str] = []
    left_out: list[int] = []
    seen = (workspace.SeenFiles(os.path.join(
        os.path.dirname(args.report) or ".", workspace.SEEN_FILE))
        if only_new or args.only_new else None)
    shared = {"vision": vision, "vision_mode": args.vision, "seen": seen,
              "on_skip": lambda name, why: skipped.append((name, why)),
              "on_unsupported": not_read.append,
              "on_left_out": left_out.append}
    store = look_only = None
    if args.drive or args.folder:
        results = scan_drive_sample(DriveIndexer(), args.download_dir, args.limit,
                                    args.audit_log, folder_id=args.folder, **shared)
        if args.folder:
            source = f"Google Drive folder {args.folder} (read-only, limit {args.limit})"
        else:
            source = f"Google Drive (read-only, limit {args.limit})"
    else:
        problem = _folder_error(args.dir)
        if problem:
            print(problem, file=sys.stderr)
            return 2
        results = scan_local_folder(args.dir, args.audit_log, **shared)
        results, store, look_only = local_drive.register(args.dir, results)
        source = f"local folder {args.dir}"
        if look_only:
            print(f"Files in {args.dir} can be scanned but not moved: "
                  f"{look_only}.")

    if skipped:
        print(f"WARNING: {len(skipped)} file(s) could not be read and are "
              "not in the results:")
        for name, why in skipped:
            print(f"  - {name}: {why}")
        if not results and not not_read:
            return 1
    if not_read:
        print(f"{len(not_read)} file(s) were not looked at:")
        for name in not_read:
            print(f"  - {name}")
    leftover = sum(left_out)
    if leftover:
        print(f"{leftover} more file(s) were left for another scan, "
              "because this one had a limit.")
    limited = sum(1 for r in results if r.vision_skipped == "daily-limit")
    if limited:
        print(f"WARNING: the vision provider's daily allowance ran out; "
              f"{limited} file(s) were judged on OCR text alone. It resets "
              "at 00:00 UTC.")
    if seen is not None and not results:
        print("No new files.")
        return 0

    if vision is not None and vision.auth_error:
        # One warning line for the whole scan, not one per file.
        print(f"WARNING: {vision.provider} vision failed — {vision.auth_error}. "
              "Vision was skipped; results are OCR-only.")

    payload = {
        "source": source,
        "action": "propose-only (read-only scan)",
        "vision_mode": args.vision,
        **({"store": store} if store else {}),
        **({"look_only": look_only} if look_only else {}),
        **({"drive_root": args.folder} if args.folder else {}),
        "vision_used_count": sum(1 for r in results if r.vision_used),
        "files_scanned": len(results),
        "not_read": not_read,
        "not_scanned": leftover,
        "results": [durable_result(r) for r in results],
    }
    workspace.write_json(args.report, payload)

    if args.proposals:
        proposals_path = (args.proposals if not args.watch
                          else _stamped(args.proposals))
        write_proposals(results, proposals_path, source=source, store=store,
                        look_only=look_only, drive_root=args.folder,
                        not_read=not_read, not_scanned=leftover or None)
        if look_only:
            print(f"Proposals file: {proposals_path} "
                  "(look only — these files cannot be approved or moved)")
        else:
            print(f"Proposals file: {proposals_path} "
                  "(approve by copying it to an approvals file and "
                  "setting approved to true on the files you accept; "
                  "see run_execute.py --help)")

    if args.html:
        image_dir = (args.download_dir if args.drive or args.folder
                     else args.dir)
        lookup = build_image_lookup([image_dir])
        page = render_html([payload], lookup)
        os.makedirs(os.path.dirname(os.path.abspath(args.html)), exist_ok=True)
        with open(args.html, "w", encoding="utf-8") as fh:
            fh.write(page)
        print(f"HTML report: {args.html}")

    print(f"\nHermes Organizer — read-only scan of {source}")
    print(f"Files scanned: {len(results)} | report: {args.report}\n")
    if not results:
        print("No images or PDFs were found in this folder.")
        if not_read:
            print("The files that were left out are listed above.")
        print("Next: put images or PDFs in the folder, or pass --dir "
              "with another folder.")
        if seen is not None:
            seen.save()
        return 0
    for r in results:
        c = r.visual_classification
        print(f"- {r.metadata.original_name}")
        print(f"  {c.category} / {c.subcategory}  (confidence {c.confidence:.2f})")
        if c.held_back:
            print(f"  held back: {c.held_back}")
        if r.duplicate_of:
            print(f"  duplicate of {r.duplicate_of}")
        if args.verbose and r.extracted_text:
            excerpt = r.extracted_text[:160]
            print(f"  text: {excerpt!r}")
        print(f"  propose: {r.proposed_filename or '(none — human review)'} -> {r.target_folder_path}")
    flagged = sum(1 for r in results if r.visual_classification.subcategory == "Requires_Human_Review")
    print(f"\n{flagged} file(s) flagged for human review (confidence < 0.60).")
    print("No files were renamed, moved, or deleted.")
    if seen is not None:
        seen.save()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
