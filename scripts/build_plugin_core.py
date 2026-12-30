#!/usr/bin/env python3
"""Copy the core into the plugin folder, so an install is complete.

Hermes installs only the ``hermes-plugin`` subfolder of this repository.
The core's source of truth is ``hermes_organizer/`` at the root; this
script copies it (and the mock-sample generator the demo needs) into the
plugin, and writes taxonomy_rules.json, the readable mirror of the
keyword rules. Commit the result. A test fails when any of it is stale.

    python scripts/build_plugin_core.py           # refresh the copy
    python scripts/build_plugin_core.py --check   # exit 1 when stale
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "hermes-plugin"


def taxonomy_json() -> bytes:
    """taxonomy.py as JSON: category -> folder name -> folder, keywords."""
    sys.path.insert(0, str(ROOT))
    from hermes_organizer.taxonomy import (
        CONFIDENCE_THRESHOLD, REVIEW_FOLDER, RULES)

    categories: dict = {}
    for rule in RULES.values():
        name = rule["folder"].strip("/").split("/")[1]
        categories.setdefault(rule["category"], {})[name] = {
            "folder": rule["folder"], "keywords": list(rule["keywords"])}
    return (json.dumps({
        "version": "0.5",
        "note": "Generated from hermes_organizer/taxonomy.py by "
                "scripts/build_plugin_core.py. Do not edit.",
        "confidence_threshold": CONFIDENCE_THRESHOLD,
        "categories": categories,
        "fallback": {"Requires_Human_Review": {
            "folder": REVIEW_FOLDER,
            "rule": f"confidence < {CONFIDENCE_THRESHOLD:.2f}"}},
    }, indent=2) + "\n").encode()


def expected() -> dict[Path, bytes]:
    """Generated path -> the content it must have."""
    files = {
        PLUGIN / "hermes_organizer" / src.name: src.read_bytes()
        for src in sorted((ROOT / "hermes_organizer").glob("*.py"))
    }
    generator = ROOT / "mock_samples" / "generate_mock_samples.py"
    files[PLUGIN / "demo" / generator.name] = generator.read_bytes()
    files[ROOT / "taxonomy_rules.json"] = taxonomy_json()
    return files


def stale() -> list[str]:
    """What differs from the source, as readable lines."""
    want = expected()
    problems = [
        f"out of date: {path.relative_to(ROOT)}"
        for path, content in want.items()
        if not path.is_file() or path.read_bytes().replace(b"\r\n", b"\n") != content.replace(b"\r\n", b"\n")
    ]
    problems += [
        f"no longer in the source: {path.relative_to(ROOT)}"
        for path in sorted((PLUGIN / "hermes_organizer").glob("*.py"))
        if path not in want
    ]
    return problems


def build() -> None:
    want = expected()
    for path, content in want.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    for path in (PLUGIN / "hermes_organizer").glob("*.py"):
        if path not in want:
            path.unlink()


def main() -> int:
    if "--check" in sys.argv[1:]:
        problems = stale()
        for line in problems:
            print(line)
        if problems:
            print("Run: python scripts/build_plugin_core.py")
        return 1 if problems else 0
    build()
    print("Generated files are up to date.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
