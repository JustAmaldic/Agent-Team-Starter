"""Versions, limits and shared helpers of the handover format."""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path

VERSION = "ats.handover.v1"
# One schema file per version; contracts/handover.v1.json is the source of truth for the shape.
SCHEMA_FILES = {VERSION: "handover.v1.json"}
CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"

# Content fields, in the order a brief shows them. "Filled" in the completeness metric means
# non-empty for exactly these fields.
CONTENT_FIELDS = ("task_received", "work_done", "files_changed", "decisions", "assumptions",
                  "interfaces", "test_results", "commits", "open_risks", "blockers", "follow_ups")
STATUS_TEST = ("passed", "failed", "skipped")
STATUS_BLOCKER = ("open", "resolved")


class HandoverError(ValueError):
    """A handover that cannot be used; the message lists every problem found."""


@lru_cache(maxsize=None)
def load_schema(version=VERSION):
    name = SCHEMA_FILES.get(version)
    if name is None:
        raise HandoverError(f"unsupported handover_version: {str(version)[:60]!r}")
    return json.loads((CONTRACTS / name).read_text(encoding="utf-8"))


def digest(value):
    """Stable sha256 of any JSON value (same recipe as checkpoints.plan_digest)."""
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def clip(text, limit):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:max(0, limit - 1)] + "\u2026"


def estimate_tokens(text):
    """Default stdlib token estimate: about one token per four characters."""
    return (len(text) + 3) // 4
