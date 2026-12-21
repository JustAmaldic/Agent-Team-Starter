# Context engine measurements

Produced by `python scripts/measure_context.py --mode both --out docs/context-engine-measurements.json`
(raw numbers per case are in that JSON). Baseline = `context_engine` off (the current prompts); result = on.
Each cell is `baseline -> engine`, averaged over 3 tasks.

| Role | Prompt tokens | Duplicate % of context | Irrelevant % of context | Superfluous tokens (dup + irrelevant) | Pinned recall % | Relevant recall % | Build ms, cold | Build ms, warm |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| planner | 1736 -> 1493 | 14.3 -> 0.0 | 26.1 -> 16.3 | 476 -> 154 (68% less) | 100.0 -> 100.0 | 95.5 -> 95.5 | 651.2 -> 916.1 | 668.0 -> 565.8 |
| implementer | 1722 -> 1460 | 14.3 -> 0.0 | 26.1 -> 14.6 | 476 -> 135 (72% less) | 100.0 -> 100.0 | 95.5 -> 95.5 | 678.7 -> 915.0 | 677.1 -> 561.5 |
| part_agent | 1756 -> 1494 | 14.3 -> 0.0 | 26.1 -> 14.6 | 476 -> 135 (72% less) | 100.0 -> 100.0 | 95.5 -> 95.5 | 733.4 -> 885.9 | 692.9 -> 570.4 |
| reviewer | 5601 -> 2375 | 15.6 -> 0.0 | 16.9 -> 16.6 | 279 -> 101 (64% less) | 100.0 -> 100.0 | 100.0 -> 100.0 | 447.1 -> 749.3 | 405.0 -> 405.5 |
| integration_reviewer | 5612 -> 2385 | 15.6 -> 0.0 | 16.9 -> 16.6 | 279 -> 101 (64% less) | 100.0 -> 100.0 | 100.0 -> 100.0 | 433.9 -> 757.9 | 410.8 -> 411.6 |
| reviser | 1580 -> 1320 | 14.9 -> 0.0 | 16.0 -> 15.4 | 278 -> 100 (64% less) | 100.0 -> 100.0 | 100.0 -> 100.0 | 328.5 -> 639.7 | 330.6 -> 332.2 |

Total superfluous context over the six roles: 2264 -> 726 tokens (68% less).

## Method

- Prompts are built against this repository by the functions the flows call (`shared_prefix`, `part_context`,
  `review_prompt`, `revision_prompt`); the inline role texts of the planner, implementer and part agent are mirrored
  in the script. Three tasks (handoff cache, decision ranking, part failures), six roles each.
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
  failing test name.
- Speed: milliseconds to build one prompt; cold = empty cache and no memo, warm = cache present (mean of 5). The Windows
  `git write-tree` behind `worktree_tree` (about 280 ms) dominates both sides.
- Learnings are a synthetic fixture (24 records: relevant, safety, policy copies, near-duplicates, UI and Docker noise,
  records about files that do not exist); this repo's own knowledge store is private.

## Reading the numbers honestly

- The 30-50% target is exceeded on this fixture (68% less superfluous context). Most of it comes from the
  fixture's policy copies, near-duplicate and irrelevant learnings and the repository map's folder list, so a real
  store with fewer copies will save less. The irrelevance metric and the engine's filter are both lexical, so part of
  that reduction is circular by construction; the independent evidence is recall.
- Pinned recall is 100% in every case (also enforced by `tests/test_context_engine.py`, with a budget of 0).
- Relevant recall is identical to the baseline (95.5% for planner, implementer and part agent, 100% otherwise). The one
  missed item in both runs is `tests/test_parallel_parts.py`, which neither the old part layer nor the engine finds for
  `part_flow.py`: it matches neither by name nor by importing the module.
- Reviewer prompts shrink the most (5.6k -> 2.4k tokens) because the failing test log (about 3k tokens) is summarised
  to errors, failing test names, the last traceback frames and the summary line.
- Quality was not measured with live agent runs: the claim is only that the labelled information is still present.
  That is why `context_engine` defaults to off.
- Build time: warm calls are equal to or faster than the baseline (cache); a cold call is roughly 150-310 ms slower
  (extra tree listing and test-file scan, cached afterwards by tree hash).
- Not covered: only the shared prefix, the part layer and the check logs go through the engine; the inline role
  texts, the plan and the diff are not touched.
