# Handover protocol between collaborating agents

Status: library only. Nothing in `ats.py`, the scheduler or the part/task flows calls it yet; this
page says where each function would be called. All functions are pure and take plain dicts, so they
also work on recorded events.

Code: `ats_modules/handover/`. Contract: `contracts/handover.v1.json`. Example:
`contracts/examples/handover.v1.example.json`. Tests: `tests/test_handover*.py`.

## Format (`ats.handover.v1`)

One handover per finished DAG node (plan_version 2, `ats_modules/dag.py`).

| Part | Fields |
| --- | --- |
| Envelope | `handover_version`, `producer {node_id, agent}`, `task_id`, `created_at` (ISO 8601 with a UTC offset; naive times are rejected and ordering uses real time), `base_commit`, `head_commit`, `plan_digest` (`checkpoints.plan_digest`), optional `node_digest` (`checkpoints.node_digest`) |
| Content | `task_received`, `work_done`, `files_changed`, `decisions {topic, decision}`, `assumptions`, `interfaces {contract, role provided/required, version and/or digest, summary}`, `test_results {command, status, commit?, summary?}`, `commits`, `open_risks {id?, text, paths?}`, `blockers {id, text, status open/resolved, paths?}`, `follow_ups {text, for_node?, paths?}` |

Every content field is required but may be empty (`[]`): a missing field means the producer forgot
it, an empty one means "nothing". Bounds: text 400 characters, paths 200, task text 1000, at most
20 entries per list (60 files, 30 commits), 24,000 characters per handover. Handovers carry
summaries, never file contents. `build()` clips text and drops trailing entries rather than failing
the part, and records how many it dropped per field in the optional `omitted` object; `validate()` rejects anything over the bounds. Handover text is untrusted agent output:
`untrusted_note()` uses the same stance as `review_handoff.handoff_note` (verify against current
code, do not assume it is correct, do not expand file ownership).

Validation (`validate.py`) reads the JSON Schema itself (a stdlib subset: type, required,
properties, additionalProperties, items, enum, const, pattern, date-time, lengths, maxItems, anyOf,
`$ref`; an unsupported keyword in a schema is an error). Errors name the path
(`interfaces[0].role: must be one of ...`). An unknown `handover_version` is rejected. A future
version registers `register_migration("ats.handover.v1", "ats.handover.v2", fn)`; `upgrade()` and
`check()` apply the chain, and a migration that does not produce its promised version is an error.
The events contract `contracts/events.v1.json` is not changed.

## Staleness and contradictions (`staleness.py`)

`stale_reasons(handover, plan, current_base=..., registry=..., is_ancestor=...)` returns
`{code, severity, detail}` items; severity `stale` means do not pass it on as current.

| Code | Severity | Meaning |
| --- | --- | --- |
| `commit_not_in_history` | stale | `base_commit` or `head_commit` is neither the current base nor an ancestor of it |
| `commit_unverifiable` | warning | git could not answer |
| `unknown_node` | stale | producer is not in the current plan |
| `node_changed` | stale | `node_digest` differs from the current plan node |
| `plan_changed` | warning | `plan_digest` differs, the node itself did not change |
| `contract_superseded` | stale | a version/digest in `interfaces` differs from the newest one the owner node provided (`contract_registry(handovers, plan)`; only the owner's handovers count) |
| `contract_owner_mismatch` | warning | the handover claims role `provided` for a contract its node does not list in `contracts_provided`; the claim is ignored by the registry and by selection, and the brief says so |
| `outside_owned_paths` | warning | `files_changed` outside the node's `owned_paths` |

Git is injected: `is_ancestor(a, b, folder) -> True/False/None`; the default `git_is_ancestor` runs
`git merge-base --is-ancestor`. `check_head=False` skips the head check for an approved part that is
not merged yet.

`find_contradictions(handovers)` reports (never resolves): same contract and version with different
digests; one test command passed in one handover and failed in another for the same commit (a test
without `commit` uses the handover's `head_commit`); a blocker id open in one and resolved in
another (the newer producer is named); one decision topic with different decisions.

## Selection (`select.py`)

`select(plan, consumer_id, handovers, budget_chars=3000, budget_tokens=None, estimator=..., stale=fn)`
returns `selected` items, `dropped` (`budget` or `stale`), `excluded_handovers`, `conflicts`,
`missing_upstream` and a `brief` text. Only the newest handover of each node is used. Relevance
(`relevance()`, lower priority number first):

0. an open blocker; a provided contract the consumer requires; a follow-up with `for_node` = consumer
1. an open risk; a decision or failed/skipped test from an upstream node (transitive `depends_on`); a file inside the consumer's `owned_paths`
2. upstream assumptions and work done; upstream follow-ups with no addressee
3. passed upstream tests

Blockers and risks from non-upstream nodes count when they touch the consumer's `owned_paths`, name
the consumer or name a contract it requires (whole-word match, so `ui-kit` does not name `ui`). A `provided` interface counts only from the node that owns the contract. Resolved blockers, contracts the consumer does not
require and files outside its paths are dropped. The note and the conflict list count toward the
budget; items that do not fit are dropped best-first, never cut.

## Metrics (`metrics.py`)

`report(plan, handovers, events, selections=None)` returns JSON-able data; `render(data)` the short
text. Without `selections` it selects for every node.

- Completeness: `completeness`, `aggregate_completeness` (per field and per producer).
- Tokens: `token_usage`: full handovers (every other node's JSON) versus the consumer's brief. Default estimator is chars/4, pass `estimator=callable` to change it.
- Information loss: `information_loss(selection)`: relevant items (same `relevance` rule) that did not reach the brief because of the budget, plus entries the upstream builders omitted for size (`omitted`; relevance unknown, so counted as lost); stale-excluded items are listed separately, handovers missing from upstream nodes are listed in `missing_upstream`. `selection_record()` is the id-only form to store in an event.
- Rework: `rework_attribution(events, plan, losses)`. Rework events: `gate_repair`, `planning_retry`, `rechecked`, and each `review_result` with `approved: false` (a revision cycle). Part number to node: `subtask_completed` summary equals the node title, else 1-based plan order. An event is attributed to missing information when it has a subtask, the node's brief lost items or an upstream handover was missing. Events without a subtask are unattributed, events of parts without loss are counted as "without loss" and the per-part rates are compared. It is a candidate link, not proof of cause.

## Where it would plug in (not done; line numbers at `eb1d7b4`)

| Step | Place | Call |
| --- | --- | --- |
| Produce | `ats_modules/part_flow.py:413`, next to the `subtask_completed` event | `build(node_id=node['id'], agent=author, task_id=..., base_commit=<base_commit event / task_flow.py:399>, head_commit=<git rev-parse HEAD of the part branch>, plan_digest=checkpoints.plan_digest(plan), node_digest=checkpoints.node_digest(node), ...)`; `review_flow.handoff_summary` (`review_flow.py:595`) gives the stat for `files_changed` |
| Validate | before the next part starts (`run_part`, `part_flow.py:302`) | `check(handover)`; on failure record and continue without it, never block the run |
| Staleness | same place, with the task branch head as `current_base` (`base_commit` recorded at `task_flow.py:381` and `:399`) | `stale_reasons(..., registry=contract_registry(all))`, `find_contradictions(all)` |
| Pass on | `part_flow.py:316-318`, next to `review_handoff.relevant_findings`/`handoff_note` | `select(...)["brief"]` appended to `previous_note` |
| Session handoff | `ats.py:942` (`session_handoff`) | no change; `select` output is a candidate for `resume_prompt` text |

Proposed event names (not added to `contracts/events.v1.json`; unknown extension events are
currently ignored by hosts): `handover_recorded` (producer, head_commit, completeness),
`handover_invalid` (errors), `handover_stale` (producer, reason codes), `handover_conflict` (codes,
between), `handover_selected` (`selection_record` plus consumer, chars, tokens). `report()` needs
only these plus the existing `gate_repair`, `planning_retry`, `rechecked`, `review_result` and
`subtask_completed` events.

## Open issues

- Secrets check: handover text is untrusted and bounded, but nothing scans it for credentials or
  personal data before it is stored or passed on (AGENTS.md forbids recording them). A scan in
  `build()` or before `handover_recorded` is still to be designed.
- Selection uses only the newest handover per node; retries are not merged.
- Decision contradictions compare normalised text; paraphrases are not detected.
