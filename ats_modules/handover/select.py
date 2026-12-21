"""Targeted selection: what the next node needs from the handovers, within a budget.

One relevance rule (`relevance`) decides what matters to a consumer node. `select` applies it and
then a budget; `metrics.information_loss` re-uses `relevant_items` so "relevant but lost" is
measured with the same rule that selected.
"""
from __future__ import annotations

from .build import NOTE
from .paths import touches
from .schema import estimate_tokens, mentions, time_key
from .staleness import contract_owners, find_contradictions, is_stale, owner_mismatches

FIELD_ORDER = ("interfaces", "blockers", "open_risks", "follow_ups", "decisions", "assumptions",
               "test_results", "work_done", "files_changed")
MAX_CONFLICTS = 5
UNREACHABLE = 99


def upstream_depths(plan, node_id):
    """{node id: distance} for every transitive depends_on of node_id (direct dependencies = 1).

    dag.validate_dag keeps its own upstream() as a local helper, so this is the same walk with
    distances, so direct dependencies can be preferred under a tight budget.
    """
    deps = {n["id"]: list(n.get("depends_on", ())) for n in plan.get("tasks", ())}
    depths, level, frontier = {}, 1, list(deps.get(node_id, ()))
    while frontier:
        nxt = []
        for name in frontier:
            if name not in depths:
                depths[name] = level
                nxt.extend(deps.get(name, ()))
        frontier, level = nxt, level + 1
    return depths


def newest_per_node(handovers):
    latest = {}
    for h in sorted(handovers, key=time_key):
        latest[h["producer"]["node_id"]] = h
    return list(latest.values())


def items_of(handover):
    """Flatten a handover into addressable items (id = node:field:index)."""
    node = handover["producer"]["node_id"]
    out = []

    def add(field, index, text, **extra):
        out.append({"id": f"{node}:{field}:{index}", "node": node, "field": field, "text": text,
                    "paths": extra.pop("paths", []), **extra})

    for i, v in enumerate(handover.get("work_done", ())):
        add("work_done", i, v)
    for i, v in enumerate(handover.get("files_changed", ())):
        add("files_changed", i, v, paths=[v])
    for i, v in enumerate(handover.get("decisions", ())):
        add("decisions", i, f"{v['topic']}: {v['decision']}")
    for i, v in enumerate(handover.get("assumptions", ())):
        add("assumptions", i, v)
    for i, v in enumerate(handover.get("interfaces", ())):
        ref = v.get("version") or (v.get("digest") or "")[:12]
        add("interfaces", i, f"{v['role']} {v['contract']} {ref}" + (f" - {v['summary']}" if v.get("summary") else ""),
            contract=v["contract"], role=v["role"])
    for i, v in enumerate(handover.get("test_results", ())):
        add("test_results", i, f"{v['status']}: {v['command']}" + (f" - {v['summary']}" if v.get("summary") else ""),
            status=v["status"])
    for i, v in enumerate(handover.get("open_risks", ())):
        add("open_risks", i, v["text"], paths=list(v.get("paths", ())))
    for i, v in enumerate(handover.get("blockers", ())):
        add("blockers", i, v["text"], paths=list(v.get("paths", ())), status=v["status"], key=v["id"])
    for i, v in enumerate(handover.get("follow_ups", ())):
        add("follow_ups", i, v["text"], paths=list(v.get("paths", ())), for_node=v.get("for_node"))
    return out


def relevance(item, node, upstream, owners=None):
    """(priority, reason) when item matters to the consumer node, else None. Lower = more important.

    A producer is upstream when it is a transitive dependency of the consumer. Rule per field:
    interfaces: only contracts the consumer requires, provided by the node that owns them; blockers/risks: open ones from upstream, or any
    producer's that touch the consumer's owned paths, name a required contract or name the consumer (whole-word match);
    follow-ups: addressed to the consumer, touching its paths, or unaddressed from upstream;
    files: those inside the consumer's owned paths; decisions, assumptions, work done and test
    results: from upstream only (passed tests last).
    """
    field, up = item["field"], item["node"] in upstream
    required = set(node.get("contracts_required", ()))
    owned = node.get("owned_paths", ())
    named = mentions(item["text"], node["id"]) or any(mentions(item["text"], c) for c in required)
    touching = touches(item["paths"], owned)
    if field == "interfaces":
        # Only the contract's owner node can provide it; a claim from another node is not information.
        owned = owners is None or owners.get(item["contract"]) == item["node"]
        return (0, "contract_required") if item["role"] == "provided" and item["contract"] in required and owned else None
    if field == "blockers":
        if item["status"] != "open":
            return None
        return (0, "open_blocker") if up or touching or named else None
    if field == "open_risks":
        return (1, "open_risk") if up or touching or named else None
    if field == "follow_ups":
        if item["for_node"] == node["id"]:
            return (0, "follow_up_for_consumer")
        if item["for_node"] is None and (touching or up):
            return (1, "owned_path") if touching else (2, "upstream_follow_up")
        return None
    if field == "files_changed":
        return (1, "owned_path") if touching else None
    if not up:
        return None
    if field == "decisions":
        return 1, "upstream_decision"
    if field == "test_results":
        return (3, "upstream_test_passed") if item["status"] == "passed" else (1, "upstream_test_" + item["status"])
    return (2, "upstream_" + field)


def relevant_items(plan, consumer_id, handovers):
    """Every relevant item for the consumer, best first, before any budget or staleness filter."""
    node = next((n for n in plan.get("tasks", ()) if n["id"] == consumer_id), None)
    if node is None:
        raise ValueError(f"unknown consumer node: {consumer_id}")
    depths = upstream_depths(plan, consumer_id)
    owners = contract_owners(plan)
    result = []
    for handover in newest_per_node(handovers):
        if handover["producer"]["node_id"] == consumer_id:
            continue
        for item in items_of(handover):
            found = relevance(item, node, set(depths), owners)
            if found:
                result.append({**item, "priority": found[0], "reason": found[1],
                               "distance": depths.get(item["node"], UNREACHABLE)})
    result.sort(key=lambda i: (i["priority"], i["distance"], FIELD_ORDER.index(i["field"]), i["id"]))
    return result


def _line(item):
    return f"- [{item['node']}] {item['field']}: {item['text']}"


def select(plan, consumer_id, handovers, *, budget_chars=3000, budget_tokens=None,
           estimator=estimate_tokens, stale=None):
    """Selection and compact brief for one consumer node.

    stale: optional callable handover -> reasons (see staleness.stale_reasons); handovers with a
    "stale" reason are excluded and their relevant items are reported as dropped (reason "stale").
    Items that do not fit the budget are dropped (reason "budget"), best-first, never truncated.
    """
    node = next((n for n in plan.get("tasks", ()) if n["id"] == consumer_id), None)
    if node is None:
        raise ValueError(f"unknown consumer node: {consumer_id}")
    latest = newest_per_node(handovers)
    excluded, usable = [], []
    for h in latest:
        reasons = stale(h) if stale else []
        if is_stale(reasons):
            excluded.append({"node": h["producer"]["node_id"], "head_commit": h["head_commit"],
                             "reasons": [r["code"] for r in reasons]})
        else:
            usable.append(h)
    banned = {e["node"] for e in excluded}
    depths = upstream_depths(plan, consumer_id)
    scope = set(depths) | {consumer_id}
    conflicts = [c for c in find_contradictions(usable) if set(c["between"]) & scope][:MAX_CONFLICTS]
    head = NOTE + f"Brief for node {consumer_id}."
    tail = ""
    mismatches = owner_mismatches(usable, plan)
    ignored = "".join(f"\n- ignored: {who} claims to provide {name}, which it does not own" for who, name in mismatches[:3])
    if conflicts:
        tail = "\nConflicts between handovers (unresolved, verify before relying on either):\n" + "\n".join(
            f"- {c['code']}: {c['detail']}" for c in conflicts)

    tail += ignored

    def fits(text):
        return len(text) <= budget_chars and (budget_tokens is None or estimator(text) <= budget_tokens)

    chosen, dropped, used = [], [], head + tail
    for item in relevant_items(plan, consumer_id, handovers):
        if item["node"] in banned:
            dropped.append({"id": item["id"], "reason": "stale"})
        elif fits(used + "\n" + _line(item)):
            chosen.append(item)
            used += "\n" + _line(item)
        else:
            dropped.append({"id": item["id"], "reason": "budget"})
    lines = sorted(chosen, key=lambda i: (i["distance"], i["node"], FIELD_ORDER.index(i["field"]), i["id"]))
    brief = head + "".join("\n" + _line(i) for i in lines) + tail
    present = {h["producer"]["node_id"] for h in latest}
    return {"consumer": consumer_id, "selected": chosen, "dropped": dropped, "excluded_handovers": excluded,
            "conflicts": conflicts, "missing_upstream": sorted(set(depths) - present),
            "owner_mismatches": [list(m) for m in owner_mismatches(usable, plan)],
            "omitted": {h["producer"]["node_id"]: h["omitted"] for h in latest
                        if h.get("omitted") and h["producer"]["node_id"] in depths},
            "available_items": sum(len(items_of(h)) for h in latest),
            "brief": brief, "chars": len(brief), "tokens": estimator(brief)}
