"""Saved export formats: a named field list plus output format.

The JQL isn't part of a preset, so one format can be reused across queries.
Presets are kept as a JSON string in the app's settings.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass

FORMATS = ("json", "csv")


@dataclass
class ExportPreset:
    fields: list[str]
    format: str = "json"


# Release notes: epic grouping, sizing and the narrative text. Mirrors the
# "Release" preset of the LINQPad JiraClient, plus Epic Type. Fields a site
# doesn't have are left out of the export with a note, not an error.
RELEASE_FIELDS = [
    "summary",
    "issuetype",
    "status",
    "created",
    "parent",
    "fixVersions",
    "Epic=parent.summary",
    "Epic Type=parent.issuetype.name",
    "Story Points",
    "Description",
    "Story",
    "Acceptance Criteria - Story",
    "Technical Analysis",
    "Steps to reproduce/or scenario",
    "Expected",
    "Actual",
]

DEFAULT_PRESETS = {"Release": ExportPreset(RELEASE_FIELDS, "csv")}


def load_presets(raw: str | None) -> dict[str, ExportPreset]:
    """Parse stored presets, skipping anything malformed rather than failing."""
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return {}
    presets = {}
    for name, value in data.items() if isinstance(data, dict) else []:
        if not isinstance(value, dict) or not isinstance(value.get("fields"), list):
            continue
        fmt = value.get("format") if value.get("format") in FORMATS else "json"
        presets[str(name)] = ExportPreset([str(f) for f in value["fields"]], fmt)
    return presets


def dump_presets(presets: dict[str, ExportPreset]) -> str:
    return json.dumps({name: asdict(p) for name, p in sorted(presets.items())})
