"""Structured handover between collaborating ATS agents (DAG parts).

A producer node writes one handover (`build`), ATS validates it (`validate`), checks it against
the current base and the other handovers (`staleness`), selects only what the next node needs
(`select`) and reports what that cost or lost (`metrics`). Nothing here is wired into the
scheduler: the modules are pure functions over plain dicts. See docs/handover.md.
"""
from .build import build, untrusted_note
from .metrics import (aggregate_completeness, completeness, estimate_tokens, information_loss,
                      render, rework_attribution, report, selection_record,
                      token_usage)
from .schema import VERSION, HandoverError, digest
from .select import relevant_items, select
from .staleness import (contract_registry, find_contradictions, git_is_ancestor, owner_mismatches,
                        stale_reasons)
from .validate import check, upgrade, validate

__all__ = ["VERSION", "HandoverError", "digest", "build", "untrusted_note", "validate", "check",
           "upgrade", "stale_reasons", "contract_registry", "owner_mismatches", "find_contradictions", "git_is_ancestor", "select",
           "relevant_items", "completeness", "aggregate_completeness", "estimate_tokens",
           "token_usage", "information_loss", "rework_attribution", "report", "render", "selection_record"]
