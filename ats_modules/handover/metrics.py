"""Handover metrics: completeness, token cost, information loss and rework attribution.

All functions take plain dicts (handovers, `select` results, ATS event dicts as stored in the
event log) so they work on recorded runs. Nothing here reads prompts or review text.
"""
from __future__ import annotations

import json

from .schema import CONTENT_FIELDS, estimate_tokens
from .select import newest_per_node, select

REWORK_KINDS = ("gate_repair", "planning_retry", "rechecked", "revision_cycle")


def _filled(value):
    return bool(value.strip()) if isinstance(value, str) else bool(value)


def completeness(handover):
    """{"fields": {name: filled}, "filled": n, "total": n, "ratio": x}. Empty is not wrong
    (a part may have no blockers); the metric shows where handovers are routinely silent."""
    fields = {name: _filled(handover.get(name)) for name in CONTENT_FIELDS}
    filled = sum(fields.values())
    return {"fields": fields, "filled": filled, "total": len(fields), "ratio": round(filled / len(fields), 3)}


def aggregate_completeness(handovers):
    """Per field: how many handovers filled it; plus the overall ratio and each producer's ratio."""
    rows = [(h["producer"]["node_id"], completeness(h)) for h in handovers]
    count = len(rows)
    per_field = {name: {"filled": sum(r["fields"][name] for _, r in rows),
                        "ratio": round(sum(r["fields"][name] for _, r in rows) / count, 3) if count else None}
                 for name in CONTENT_FIELDS}
    total = sum(r["filled"] for _, r in rows)
    return {"handovers": count, "per_field": per_field,
            "overall": round(total / (count * len(CONTENT_FIELDS)), 3) if count else None,
            "per_producer": {node: r["ratio"] for node, r in rows}}


def selection_record(selection):
    """Compact, event-sized form of a `select` result (ids only, no text)."""
    return {"consumer": selection["consumer"],
            "selected": [i["id"] if isinstance(i, dict) else i for i in selection["selected"]],
            "dropped": list(selection["dropped"]), "excluded_handovers": list(selection.get("excluded_handovers", ())),
            "missing_upstream": list(selection.get("missing_upstream", ())),
            "owner_mismatches": list(selection.get("owner_mismatches", ())), "omitted": dict(selection.get("omitted", {})),
            "available_items": selection.get("available_items"), "chars": selection["chars"], "tokens": selection["tokens"]}


def information_loss(selection):
    """Relevant information that did not reach the consumer's brief.

    Lost = relevant items dropped by the budget, plus entries the producers' builders omitted from
    upstream handovers because of the size bounds (`omitted`, counted per field; their relevance is
    unknown, so they count as loss). "Relevant" is exactly what `select.relevance` marks for that
    consumer. Items of a handover excluded as stale are reported separately (deliberate, not loss),
    and upstream nodes with no handover at all are listed as missing.
    Works on a `select` result or on its `selection_record`.
    """
    selected = len(selection["selected"])
    dropped = selection["dropped"]
    budget = [d["id"] for d in dropped if d["reason"] == "budget"]
    stale = [d["id"] for d in dropped if d["reason"] == "stale"]
    omitted = sum(n for fields in selection.get("omitted", {}).values() for n in fields.values())
    relevant = selected + len(budget) + omitted
    lost = len(budget) + omitted
    return {"consumer": selection["consumer"], "relevant": relevant + len(stale), "delivered": selected,
            "lost": lost, "lost_budget": len(budget), "lost_omitted": omitted, "lost_ids": budget,
            "stale_excluded": len(stale), "missing_upstream": list(selection.get("missing_upstream", ())),
            "loss_ratio": round(lost / relevant, 3) if relevant else 0.0}


def token_usage(handovers, selections, estimator=estimate_tokens):
    """Tokens of passing every handover whole vs passing only each consumer's brief.

    For a consumer the "full" alternative is every other node's handover as compact JSON. The
    estimator is pluggable (text -> int); the default is about chars / 4.
    """
    latest = newest_per_node(handovers)
    full = {h["producer"]["node_id"]: estimator(json.dumps(h, ensure_ascii=False, separators=(",", ":")))
            for h in latest}
    rows = {}
    for consumer, selection in selections.items():
        whole = sum(t for node, t in full.items() if node != consumer)
        brief = estimator(selection["brief"]) if "brief" in selection else selection["tokens"]
        rows[consumer] = {"full": whole, "selection": brief,
                          "saved_ratio": round(1 - brief / whole, 3) if whole else None}
    full_total = sum(r["full"] for r in rows.values())
    sel_total = sum(r["selection"] for r in rows.values())
    return {"per_consumer": rows, "full": full_total, "selection": sel_total,
            "saved_ratio": round(1 - sel_total / full_total, 3) if full_total else None}


def subtask_nodes(plan, events):
    """{subtask number: node id}: from subtask_completed events (their summary is the part title),
    else the 1-based order of the plan. Part numbers are not guaranteed to follow plan order, so the
    event wins."""
    by_title = {n["title"].strip(): n["id"] for n in plan.get("tasks", ())}
    mapping = {i + 1: n["id"] for i, n in enumerate(plan.get("tasks", ()))}
    for event in events:
        if event.get("event_type") == "subtask_completed" and isinstance(event.get("subtask"), int):
            node = by_title.get(str(event.get("summary", "")).strip())
            if node:
                mapping[event["subtask"]] = node
    return mapping


def rework_events(events):
    """(kind, subtask or None) per rework event: gate_repair, planning_retry, rechecked, and every
    review_result that did not approve (it starts a revision cycle)."""
    found = []
    for e in events:
        kind = e.get("event_type")
        part = e.get("subtask") if isinstance(e.get("subtask"), int) and not isinstance(e.get("subtask"), bool) else None
        if kind in ("gate_repair", "planning_retry", "rechecked"):
            found.append((kind, part))
        elif kind == "review_result" and e.get("approved") is False:
            found.append(("revision_cycle", part))
    return found


def rework_attribution(events, plan, losses, node_by_subtask=None):
    """Link rework to parts whose brief had information loss.

    Rule (a candidate link, not proof of cause): a rework event is attributed to missing
    information when it carries a subtask number, that number maps to a node, and that node's
    brief had loss: information_loss()["lost"] > 0 or an upstream handover was missing. Events with
    no subtask (planning_retry is task-level) or whose node has no loss entry are "unattributed";
    events of parts whose brief lost nothing count as "without_loss". Rates compare rework events
    per part with loss and per part without it.
    losses: {node id: information_loss(...) result}.
    """
    mapping = node_by_subtask or subtask_nodes(plan, events)
    by_part = {}
    totals = {"attributed": 0, "without_loss": 0, "unattributed": 0}
    for kind, part in rework_events(events):
        node = mapping.get(part)
        loss = losses.get(node)
        if node is None or loss is None:
            totals["unattributed"] += 1
            continue
        had = loss["lost"] > 0 or bool(loss.get("missing_upstream"))
        row = by_part.setdefault(node, {"had_loss": had, **{k: 0 for k in REWORK_KINDS}})
        row[kind] += 1
        totals["attributed" if had else "without_loss"] += 1
    with_loss = [n for n, l in losses.items() if l["lost"] > 0 or l.get("missing_upstream")]
    without = [n for n in losses if n not in with_loss]
    rate = lambda count, parts: round(count / len(parts), 3) if parts else None
    return {"rework_events": sum(totals.values()), **totals, "by_part": by_part,
            "parts_with_loss": len(with_loss), "parts_without_loss": len(without),
            "rate_with_loss": rate(totals["attributed"], with_loss),
            "rate_without_loss": rate(totals["without_loss"], without)}


def report(plan, handovers, events=(), selections=None, estimator=estimate_tokens, budget_chars=3000):
    """Everything above for one run as JSON-able data. Without `selections` a brief is selected for
    every node of the plan with the given budget."""
    selections = selections or {n["id"]: select(plan, n["id"], handovers, budget_chars=budget_chars,
                                                estimator=estimator) for n in plan["tasks"]}
    losses = {c: information_loss(s) for c, s in selections.items()}
    relevant = sum(l["relevant"] - l["stale_excluded"] for l in losses.values())
    lost = sum(l["lost"] for l in losses.values())
    return {"completeness": aggregate_completeness(newest_per_node(handovers)),
            "tokens": token_usage(handovers, selections, estimator),
            "information_loss": {"per_consumer": losses, "relevant": relevant, "lost": lost,
                                 "loss_ratio": round(lost / relevant, 3) if relevant else 0.0},
            "rework": rework_attribution(list(events), plan, losses)}


def render(data):
    """Short text report (a few lines per section, no handover text)."""
    c, t, i, r = data["completeness"], data["tokens"], data["information_loss"], data["rework"]
    pct = lambda x: "unknown" if x is None else f"{round(x * 100)}%"
    lines = ["# Handover report", "",
             f"- Handovers: {c['handovers']}; fields filled overall: {pct(c['overall'])}",
             "- Least filled: " + (", ".join(f"{k} {pct(v['ratio'])}" for k, v in sorted(
                 c["per_field"].items(), key=lambda kv: (kv[1]["ratio"] is None, kv[1]["ratio"] or 0))[:3]) or "none"),
             f"- Tokens: full handovers {t['full']}, selections {t['selection']} (saved {pct(t['saved_ratio'])})",
             f"- Information loss: {i['lost']} of {i['relevant']} relevant items did not reach a brief ({pct(i['loss_ratio'])})"]
    for node, loss in sorted(i["per_consumer"].items()):
        if loss["lost"] or loss["missing_upstream"]:
            lines.append(f"  - {node}: lost {loss['lost']}"
                         + (f", no handover from {', '.join(loss['missing_upstream'])}" if loss["missing_upstream"] else ""))
    lines.append(f"- Rework: {r['rework_events']} events; {r['attributed']} in parts with information loss, "
                 f"{r['without_loss']} in parts without, {r['unattributed']} unattributable")
    lines.append(f"  - per part: with loss {r['rate_with_loss'] if r['rate_with_loss'] is not None else 'unknown'}, "
                 f"without {r['rate_without_loss'] if r['rate_without_loss'] is not None else 'unknown'} "
                 "(a candidate link, not proof of cause)")
    return "\n".join(lines) + "\n"
