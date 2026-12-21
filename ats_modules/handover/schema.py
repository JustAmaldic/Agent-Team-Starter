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


def parse_time(value):
    """Aware datetime from an ISO 8601 string, or None when invalid or without a UTC offset."""
    import datetime as dt
    try:
        moment = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def time_key(handover):
    """Sort key by real time (offsets respected); unparseable timestamps sort first."""
    import datetime as dt
    return parse_time(handover.get("created_at")) or dt.datetime.min.replace(tzinfo=dt.timezone.utc)


def mentions(text, name):
    """True when name occurs in text as a whole token (not inside a longer id such as ui-kit)."""
    import re
    return re.search(r"(?<![A-Za-z0-9_-])" + re.escape(name) + r"(?![A-Za-z0-9_-])", text, re.I) is not None
