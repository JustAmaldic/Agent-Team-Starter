# Context engine

`ats_modules/context_engine/` assembles the context an agent gets per role: relevant files, no duplicates, no
stale or unrelated learnings, within a token budget, with the essential instructions protected. It works next to the
existing project memory (`knowledge_select`, the vetted learnings) and the repository context (`context_pack`); it
does not replace or write to either. Numbers: [context-engine-measurements.md](context-engine-measurements.md).

## Integration point and switch

Config key `context_engine` in `.ats-project.json` (default `false`). With it off nothing in the engine runs and every
prompt is what it was before. Two entry points in `ats_modules/review_flow.py`, both delegating to
`context_engine/integration.py`:

- `shared_prefix(..., role=)`: policy, test-environment note, style brief, learnings, screen map and repository map
  go through `integration.prefix` (used by every role: planner, implementer, part agent, reviewer, integration
  reviewer, reviser).
- `part_context(..., role=)`: the part layer comes from `integration.part` (outline with `path:line`, tests that belong
  to the files by name or by importing them, local imports).
- `checks_for_prompt(checks, summarize)` / `review_prompt(..., summarize_logs=)`: failing check output is summarised.

Any exception inside the engine is swallowed and the old text is used. `ats.py` itself is unchanged.

## Config

| Key | Default | Meaning |
| --- | --- | --- |
| `context_engine` | `false` | switch |
| `context_budget` | `5000` | tokens (chars/4) of context per role: a number, or `{"default": 5000, "reviewer": 8000}`. Invalid values fall back to the default |

## Role profiles (`profiles.py`)

A profile sets the order in which unpinned sections claim the budget and each section's share of it:
`implementer` (decisions, part, knowledge, style, repo), `part_agent` (part first, 45%), `planner` (repo map first and
kept whole, more files), `reviewer` / `integration_reviewer` (check logs first, then decisions and knowledge),
`reviser` (logs, part). Unknown roles use `implementer`.

## What it does

- Selects files: `files.part_section` reuses `context_pack` (tree entries, owned files, outlines, local imports) and adds
  line numbers, relevance-ranked definitions for large files, tests by name and tests that import the module.
- Removes duplicates: a line is dropped when an earlier line (pinned text first) is the same or nearly the same after
  removing list marker, kind tag, evidence note and `K:` reference (equal, 80% word overlap, or contained).
- Drops irrelevant lines: no word in common with the task and its files (rules, the style lead, and a planner's
  repository map are exempt) and long lists are cut to the items that touch the task.
- Summarises logs (`logs.py`): failing test names, error lines (repeats counted), last traceback frames, summary line.
- Keeps earlier decisions: decisions stay when they match the task or are safety rules (`knowledge_select` ranking
  is untouched; the engine thins its output).
- References: learnings keep `[K:<id>]`, outline lines carry `path:line`; the report lists them.
- Staleness: a learning or part line that names only files that are not in the tree is dropped (`stale_records` also
  flags records older than a given age; not wired to a config key).

## Pinned content

Pinned sections are returned byte for byte whatever the budget: policy essentials, role and test-environment
instructions, the lead sentence of the style brief and safety rules among the learnings (`knowledge_select.SAFETY`).
Pinned text is never removed as a duplicate of other text. If pinned text alone exceeds the budget it is all included and
the report says so (`pinned_overrun`, `overrun_tokens`). Callers that build role instructions, the task, acceptance
criteria, diff and checks themselves put them outside the engine, which never touches them. Tested with budget 0.

## Cache and staleness

`assemble` caches its result as `context-cache/engine-<key>.json` next to the existing context cache; the key covers
role, budget, task, files, section texts, the blob ids of the files the sections describe and the tree's path list, so a
changed file gives a new key. The part layer is cached under the tree hash. The tree used for staleness is taken once
per task (like the repository map and the learnings, so the prefix stays identical for provider prompt caching). The
cache keeps at most 300 entries.

## Relation to the handover module

`ats_modules/handover/` (branch `claude/handover-protocol`) defines what one agent passes to the next. The context
engine decides what each agent is given from the project's memory and files. They do not share code: a handover note can
be an ordinary section for the engine, and the engine's pinned/dedup rules apply to it the same way.

## Limits

Relevance is lexical (words and paths), not semantic. Quality with live agents has not been measured; see the report.
