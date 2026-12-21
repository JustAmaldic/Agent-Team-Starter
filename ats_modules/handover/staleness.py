"""Staleness and contradiction detection for handovers.

Both return plain lists of {"code", "severity", "detail"} so a caller can log, filter or show
them. Severity "stale" means the handover should not be passed on as if current; "warning" means
pass it on but say so; "conflict" is used for disagreements between handovers.
"""
from __future__ import annotations

import subprocess

from .paths import in_owned
from .schema import time_key


def git_is_ancestor(ancestor, descendant, folder=None):
    """Default git access: `git merge-base --is-ancestor`. True also when both are the same commit.

    Returns None when git cannot answer (unknown commit, no repository), so the caller can say
    "unverifiable" instead of calling the handover stale.
    """
    try:
        result = subprocess.run(["git", "merge-base", "--is-ancestor", ancestor, descendant],
                                cwd=folder, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return {0: True, 1: False}.get(result.returncode)


def _node(plan, node_id):
    return next((n for n in (plan or {}).get("tasks", []) if n.get("id") == node_id), None)


def _newest(handovers):
    return sorted(handovers, key=time_key)


def contract_owners(plan):
    """{contract: node id} from contracts_provided in the plan (dag.validate_dag allows one owner)."""
    return {c: n["id"] for n in (plan or {}).get("tasks", ()) for c in n.get("contracts_provided", ())}


def owner_mismatches(handovers, plan):
    """[(producer, contract)] where a handover claims role "provided" for a contract its node does not own."""
    owners = contract_owners(plan)
    return sorted({(h["producer"]["node_id"], i["contract"]) for h in handovers for i in h.get("interfaces", ())
                   if i.get("role") == "provided" and owners.get(i["contract"]) != h["producer"]["node_id"]})


def contract_registry(handovers, plan):
    """{contract: {"version", "digest", "owner"}} from the newest handover of the owner node.

    The owner is the node whose plan entry lists the contract in contracts_provided. A "provided"
    claim from any other node never enters the registry (see owner_mismatches / the
    contract_owner_mismatch reason), so a consumer or unrelated node cannot supersede the owner.
    """
    owners, registry = contract_owners(plan), {}
    for h in _newest(handovers):
        for item in h.get("interfaces", ()):
            if item.get("role") == "provided" and owners.get(item["contract"]) == h["producer"]["node_id"]:
                registry[item["contract"]] = {"version": item.get("version"), "digest": item.get("digest"),
                                              "owner": h["producer"]["node_id"], "created_at": h.get("created_at")}
    return registry


def stale_reasons(handover, plan, *, current_base, registry=None, is_ancestor=git_is_ancestor,
                  folder=None, check_head=True):
    """Why this handover may no longer be trusted. Empty list = current.

    current_base: commit the next node starts from (the task branch head after merged parts).
    registry: contract_registry(...) of the newest handovers; pass it to detect superseded contracts.
    is_ancestor(a, b, folder) -> True/False/None is injectable; None (unverifiable) is a warning.
    check_head=False skips the head check for a part that is approved but not merged yet.
    """
    reasons = []

    def add(code, severity, detail):
        reasons.append({"code": code, "severity": severity, "detail": detail})

    producer = handover["producer"]["node_id"]
    node = _node(plan, producer)
    if node is None:
        add("unknown_node", "stale", f"producer {producer} is not a node of the current plan")
    for label, commit in (("base_commit", handover["base_commit"]),
                          ("head_commit", handover["head_commit"] if check_head else None)):
        if commit is None or commit == current_base:
            continue
        answer = is_ancestor(commit, current_base, folder)
        if answer is False:
            add("commit_not_in_history", "stale",
                f"{label} {commit[:12]} is not equal to or an ancestor of the current base {str(current_base)[:12]}")
        elif answer is None:
            add("commit_unverifiable", "warning", f"git could not relate {label} {commit[:12]} to the current base")
    if node is not None:
        from ..checkpoints import node_digest, plan_digest
        if handover.get("node_digest") and handover["node_digest"] != node_digest(node):
            add("node_changed", "stale", f"plan node {producer} changed since this handover")
        elif plan_digest(plan) != handover["plan_digest"]:
            add("plan_changed", "warning", "the plan changed since this handover (this node is unchanged or unknown)")
        outside = [p for p in handover.get("files_changed", ()) if not in_owned(p, node.get("owned_paths", ()))]
        if outside:
            add("outside_owned_paths", "warning",
                f"{len(outside)} changed file(s) outside owned_paths of {producer}: " + ", ".join(outside[:5]))
    owners = contract_owners(plan)
    for item in handover.get("interfaces", ()):
        if item.get("role") == "provided" and owners.get(item["contract"]) != producer:
            add("contract_owner_mismatch", "warning",
                f"{producer} claims to provide {item['contract']}, owned by {owners.get(item['contract']) or 'no node'}; ignored")
            continue
        current = (registry or {}).get(item["contract"])
        if current is None:
            continue
        for key in ("version", "digest"):
            if item.get(key) and current.get(key) and item[key] != current[key]:
                add("contract_superseded", "stale",
                    f"{item['contract']} {key} {item[key]} was superseded by {current['owner']} ({current[key]})")
                break
    return reasons


def is_stale(reasons):
    return any(r["severity"] == "stale" for r in reasons)


def find_contradictions(handovers):
    """Disagreements between handovers (or inside one). Each has code, severity "conflict",
    detail and the producers involved (`between`). Later timestamps are named so a human can see
    which side is newer; nothing is resolved automatically."""
    found = []

    def add(code, detail, *sources):
        found.append({"code": code, "severity": "conflict", "detail": detail,
                      "between": sorted({s for s in sources})})

    contracts, tests, blockers, decisions = {}, {}, {}, {}
    for h in _newest(handovers):
        who, when = h["producer"]["node_id"], time_key(h)
        for i in h.get("interfaces", ()):
            if i.get("digest") and i.get("version"):
                key = (i["contract"], i["version"])
                if key in contracts and contracts[key][0] != i["digest"]:
                    add("contract_digest_mismatch", f"{i['contract']} {i['version']} has digest "
                        f"{contracts[key][0][:12]} and {i['digest'][:12]}", who, contracts[key][1])
                contracts.setdefault(key, (i["digest"], who))
        for t in h.get("test_results", ()):
            key = (t.get("commit") or h["head_commit"], t["command"])
            tests.setdefault(key, {})[who] = t["status"]
            states = {s for s in tests[key].values() if s in ("passed", "failed")}
            if states == {"passed", "failed"}:
                add("test_result_conflict", f"`{t['command']}` on {key[0][:12]} is both passed and failed",
                    *tests[key])
        for b in h.get("blockers", ()):
            seen = blockers.setdefault(b["id"], {})
            seen[who] = (b["status"], when)
            if {s for s, _ in seen.values()} == {"open", "resolved"}:
                add("blocker_status_conflict", f"blocker {b['id']} is resolved by one handover and open in another "
                    "(latest: " + max(seen.items(), key=lambda kv: kv[1][1])[0] + ")", *seen)
        for d in h.get("decisions", ()):
            seen = decisions.setdefault(d["topic"].strip().lower(), {})
            seen[who] = " ".join(d["decision"].lower().split())
            if len(set(seen.values())) > 1:
                add("decision_conflict", f"decision on {d['topic']!r} differs between producers", *seen)
    unique, keys = [], set()
    for item in found:   # a conflict is reported once per code and subject
        key = (item["code"], item["detail"], tuple(item["between"]))
        if key not in keys:
            keys.add(key)
            unique.append(item)
    return unique
