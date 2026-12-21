# Context engine measurements

Produced by `python scripts/measure_context.py --mode both --out docs/context-engine-measurements.json`
(raw numbers per case are in that JSON). Baseline = `context_engine` off (the current prompts); result = on.
Each cell is `baseline -> engine`, averaged over 3 tasks.

| Role | Prompt tokens | Duplicate % of context | Irrelevant % of context | Superfluous tokens (dup + irrelevant) | Pinned recall % | Relevant recall % | Build ms, cold | Build ms, warm |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| planner | 1414 -> 1242 | 15.7 -> 12.7 | 16.7 -> 14.3 | 278 -> 187 (33% less) | 100.0 -> 100.0 | 100.0 -> 100.0 | 332.8 -> 641.8 | 326.6 -> 315.7 |
| implementer | 1722 -> 1548 | 14.3 -> 8.7 | 26.1 -> 13.3 | 476 -> 223 (53% less) | 100.0 -> 100.0 | 95.5 -> 95.5 | 655.0 -> 869.2 | 640.9 -> 564.0 |
| part_agent | 1756 -> 1582 | 14.3 -> 8.7 | 26.1 -> 13.3 | 476 -> 223 (53% less) | 100.0 -> 100.0 | 95.5 -> 95.5 | 664.6 -> 865.1 | 650.9 -> 546.2 |
| reviewer | 2730 -> 2463 | 15.6 -> 12.7 | 16.9 -> 14.5 | 279 -> 189 (32% less) | 100.0 -> 100.0 | 83.3 -> 100.0 | 435.4 -> 699.6 | 401.5 -> 380.4 |
| integration_reviewer | 2741 -> 2473 | 15.6 -> 12.7 | 16.9 -> 14.5 | 279 -> 189 (32% less) | 100.0 -> 100.0 | 83.3 -> 100.0 | 391.7 -> 697.9 | 385.8 -> 406.0 |
| reviser | 1580 -> 1408 | 14.9 -> 11.9 | 16.0 -> 13.6 | 278 -> 188 (32% less) | 100.0 -> 100.0 | 100.0 -> 100.0 | 318.8 -> 642.9 | 313.6 -> 329.1 |

Total superfluous context over the six prompts: 2066 -> 1199 tokens (42% less).

## Method

- Prompts are built against this repository by the functions the flows call, with the roles as the flows really use
  them: every prompt starts with the same `shared_prefix` (one engine profile, so the provider prompt cache keeps
  working); the part layer comes from `part_context` with role `planner` (task_flow, shown as `implementer`) or
  `part_agent` (run_part); `planner` (pre-planning) carries no part layer; reviewer, integration reviewer and reviser
  are the shared prefix plus `review_prompt` / `revision_prompt`. The inline role texts are mirrored in the script.
  Three tasks (handoff cache, decision ranking, part failures), six prompts each.
- Check output: a raw pytest-style log of about 10,000 characters goes through `review_flow.kept_output`, as in
  `run_checks`. Baseline keeps its last 1000 characters; the engine keeps a 1000-character summary of the whole log.
- Size: characters; tokens estimated as chars/4.
- The prompt is split into pinned text (policy, role instructions and contracts, task, acceptance, diff, checks; matched
  by exact string) and context text (style brief, learnings, screen map, repository map, part files).
- Duplicate: context lines (list items for long lists) that repeat an earlier line of the prompt, pinned text included,
  after removing list marker, kind tag, evidence note and `K:` reference; equal, or at least 80% word overlap, or one
  contained in the other (at least 6 words).
- Irrelevant: context lines/items with no word in common with the task, its files, tests and definitions. Strict and
  lexical; headers count too. A line that is a duplicate is counted as duplicate only.
- Recall: hand-labelled items per task and role. Pinned: policy, safety rule `K:safe0001`, role contracts
  (`VERDICT`, `ATS_FINDINGS_JSON`, ...), the task and its acceptance line. Relevant: owned file paths, the
  definitions to change, the tests that belong to them, the three learnings about the area, and for reviewers the
  failing test name, the error line and the last traceback frame.
- Speed: milliseconds to build one prompt; cold = empty cache and no memo, warm = cache present (mean of 5). The Windows
  `git write-tree` behind `worktree_tree` (about 280 ms) dominates both sides.
- Learnings are a synthetic fixture (24 records: relevant, safety, policy copies, near-duplicates, UI and Docker noise,
  records about files that do not exist); this repo's own knowledge store is private.

## Reading the numbers honestly

- Dedup and irrelevance are partly circular: the metric and the engine's filter use the same lexical notions
  (normalised sentence overlap, word overlap with the task), and the fixture was written with copies and noise in it.
  The reduction shows the filter does what it is designed to do on such input; it is not proof that a real knowledge
  store carries this much waste. Recall of the hand-labelled items is the independent evidence.
- Every `[rule]` learning is pinned (and so is the style_guide note block), and pinned text is never removed as a
  duplicate. Rules that copy the policy therefore stay, which is why duplicates are not 0% any more.
- Pinned recall is 100% in every case (also enforced by `tests/test_context_engine.py`, with a budget of 0).
- Relevant recall never drops. Reviewers go from 83.3% to 100%: the engine keeps the error line and the last
  traceback frame of a 10,000-character log, the plain tail does not. The one item missed in both runs for the
  implementer and part agent is `tests/test_parallel_parts.py`, which neither the old part layer nor the engine finds
  for `part_flow.py` (it matches neither by name nor by importing the module).
- Reviewers no longer shrink by thousands of tokens: production already truncates check output to 1000 characters.
  The earlier report measured an untruncated log, which production never sends. The engine's gain on checks is what
  the 1000 characters contain, not their size.
- Quality was not measured with live agent runs: the claim is only that the labelled information is still present.
  That is why `context_engine` defaults to off.
- Build time: warm calls are equal or faster than the baseline (cache); a cold call is roughly 250-400 ms slower
  (extra tree listing and test-file scan, cached afterwards by tree hash).
- Not covered: only the shared prefix, the part layer and the check output go through the engine; the inline role
  texts, the plan and the diff are not touched.
