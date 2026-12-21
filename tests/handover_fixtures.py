"""Shared sample plan and handover builder for the handover tests."""
from ats_modules import checkpoints
from ats_modules.handover import build

BASE = "a" * 40
HEAD = "b" * 40

PLAN = {"plan_version": 2, "tasks": [
    {"id": "contracts", "title": "Define the orders contract", "depends_on": [],
     "owned_paths": ["src/contracts/"], "contracts_provided": ["orders_schema"]},
    {"id": "api", "title": "Build the orders endpoint", "depends_on": ["contracts"],
     "owned_paths": ["src/api/"], "contracts_required": ["orders_schema"]},
    {"id": "ui", "title": "Build the orders screen", "depends_on": ["api"],
     "owned_paths": ["src/ui/", "tests/test_ui*.py"], "contracts_required": ["orders_schema"]},
    {"id": "docs", "title": "Write the user documentation", "depends_on": [],
     "owned_paths": ["docs/"]},
]}


def make(node, created_at="2026-12-21T09:00:00+00:00", **fields):
    node_def = next(n for n in PLAN["tasks"] if n["id"] == node)
    values = dict(node_id=node, agent="codex", task_id="task-1", base_commit=BASE, head_commit=HEAD,
                  plan_digest=checkpoints.plan_digest(PLAN), node_digest=checkpoints.node_digest(node_def),
                  task_received=f"Do {node}", created_at=created_at, work_done=[f"{node} done"],
                  files_changed=[node_def["owned_paths"][0].rstrip("/") + "/main.py"])
    values.update(fields)
    return build(**values)
