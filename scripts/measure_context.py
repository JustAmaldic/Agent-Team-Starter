#!/usr/bin/env python
"""Measure the context ATS gives each agent role, with the context engine off and on.

Usage: python scripts/measure_context.py [--mode baseline|engine|both] [--out docs/context-engine-measurements.json]

It assembles, against THIS repository, the prompt of every role (planner, implementer, part agent, reviewer,
integration reviewer, reviser) for three representative tasks, by calling the same functions the flows call
(review_flow.shared_prefix / part_context / review_prompt / revision_prompt). The inline role texts of the
flows that build their prompt in place (planner, implementer, part agent) are mirrored here, short.

Method (all numbers are reproducible; nothing is sampled):
- size: characters, and tokens estimated as chars/4.
- the prompt is split into PINNED text (policy, role instructions, contracts, task, diff, checks: matched
  by exact string) and CONTEXT text (everything else: style brief, learnings, screen, repository map, part files).
- duplication: share of context lines/list items that repeat (normalised, or >=80% word overlap) an earlier
  line or item of the prompt, pinned text included.
- irrelevance: share of context lines/list items with no word in common with the task, its files and the
  hand-labelled relevant items below. A strict, lexical heuristic: it also counts section headers.
- superfluous = duplicate + irrelevant (each unit counted once), in characters of context.
- recall: hand-labelled items that must be in the prompt of the role (pinned items: 100% required).
- speed: milliseconds to build one role prompt, cold (new cache) and warm (cache present, mean of 5).
The learnings are a fixed synthetic fixture (the project's own knowledge store is private), see KNOWLEDGE.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
STATE = tempfile.mkdtemp(prefix='ats-measure-')
os.environ['ATS_STATE_DIR'] = STATE

import ats  # noqa: E402
from ats_modules import knowledge_select, review_flow  # noqa: E402
from ats_modules.context_engine import integration, textutil  # noqa: E402

SAFETY_REF = 'K:safe0001'
KNOWLEDGE = [  # id, kind, title, observation, evidence
    ('safe0001', 'rule', 'Never push or merge into main', 'Agents never push or merge into main; a human merges the pull request.', ['POLICY.md']),
    ('safe0002', 'rule', 'Never delete data without a backup', 'Do not delete user data or rewrite history; ask first.', ['POLICY.md']),
    ('policy01', 'rule', 'Agents never approve their own work', 'The implementer never approves its own work; the other agent reviews the actual diff and test results.', ['AGENTS.md']),
    ('policy02', 'rule', 'Add tests for behaviour changes', 'Add or update tests for behaviour changes; keep changes minimal and in the existing style.', ['AGENTS.md']),
    ('hand0001', 'decision', 'review_handoff keeps findings bounded', 'relevant_findings in ats_modules/review_handoff.py returns at most a bounded number of findings per subtask so prompts stay small.', ['ats_modules/review_handoff.py:17']),
    ('hand0002', 'lesson', 'Cache keys must include the history', 'A cache for review_handoff results must be keyed by the findings history and owned paths or stale notes leak into later reviews.', ['tests/test_review_handoff.py']),
    ('hand0003', 'lesson', 'handoff_note formatting is asserted in tests', 'tests/test_review_handoff.py asserts the handoff_note text; change both together.', ['tests/test_review_handoff.py']),
    ('sele0001', 'decision', 'Decisions rank above lessons', 'In knowledge_select.select rules and decisions are ordered before lessons, patterns, feedback and findings (PRIORITY).', ['ats_modules/knowledge_select.py:30']),
    ('sele0002', 'lesson', 'Selection is lexical on purpose', 'knowledge_select.score counts shared words between the learning and the task; no embeddings, keep it standard library.', ['ats_modules/knowledge_select.py']),
    ('sele0003', 'finding', 'Safety rules must never be dropped by the budget', 'select() keeps safety rules even when the budget is exhausted; a test in tests/test_token_efficiency.py covers it.', ['tests/test_token_efficiency.py']),
    ('part0001', 'decision', 'Integration review sees every part', 'part_flow.integration_review reviews the combined diff of all parts after the parts merged; part failures must be reported there.', ['ats_modules/part_flow.py']),
    ('part0002', 'lesson', 'run_part resumes unfinished worktrees', 'part_flow.run_part repairs unfinished changes of a resumed worktree before starting; do not reset it.', ['ats_modules/part_flow.py']),
    ('part0003', 'finding', 'task_flow records subtask failures', 'task_flow and part_flow record subtask failures as events; keep the event names stable for the run report.', ['ats_modules/task_flow.py', 'ats_modules/run_report.py']),
    ('ui000001', 'lesson', 'Use the existing CSS tokens', 'New colours in the web UI must use the design tokens in styles/theme.css.', ['styles/theme.css']),
    ('ui000002', 'lesson', 'Buttons use the primary class', 'Primary buttons use the btn-primary class in app.css; never inline styles.', ['app.css']),
    ('ui000003', 'finding', 'Settings screen layout breaks on mobile', 'The settings screen in web/settings.tsx overflows at 360px width.', ['web/settings.tsx']),
    ('dock0001', 'lesson', 'Docker image pinned by digest', 'The Dockerfile pins the base image by digest; update it with the weekly job.', ['Dockerfile']),
    ('dock0002', 'pattern', 'Compose files per environment', 'docker-compose.prod.yml and docker-compose.dev.yml are separate; do not merge them.', ['docker-compose.prod.yml']),
    ('old00001', 'decision', 'Legacy exporter format', 'ats_modules/legacy_exporter.py writes CSV with semicolons for the old accounting import.', ['ats_modules/legacy_exporter.py']),
    ('old00002', 'lesson', 'Retired scheduler flag', 'The flag in ats_modules/old_scheduler.py must stay false on Windows.', ['ats_modules/old_scheduler.py']),
    ('dup00001', 'lesson', 'Add tests for behaviour changes', 'Add or update tests for behaviour changes; keep changes minimal and in the existing style of the project.', ['AGENTS.md']),
    ('dup00002', 'lesson', 'Reviewers inspect the actual diff', 'Reviews must inspect the actual diff and test results, not just the implementer summary; the implementer never approves its own work.', ['POLICY.md']),
    ('dup00003', 'pattern', 'Handoff notes stay bounded', 'relevant_findings in ats_modules/review_handoff.py returns a bounded number of findings per subtask so prompts stay small.', ['ats_modules/review_handoff.py']),
    ('misc0001', 'feedback', 'Prefer short commit messages', 'Commit messages should be one line.', ['git log']),
    ('misc0002', 'pattern', 'Log files go to the state directory', 'Agent output is stored outside the repository in the state directory.', ['ats.py']),
]
RECORDS = [{'id': i, 'kind': k, 'title': t, 'observation': o, 'evidence': e, 'status': 'approved',
            'created_at': f'2026-11-{n % 28 + 1:02d}T10:00:00+00:00'} for n, (i, k, t, o, e) in enumerate(KNOWLEDGE)]

FAILING_LOG = '\n'.join(
    ['============================= test session starts ============================='] +
    [f'tests/test_module_{n:02d}.py ' + '.' * (20 + n % 7) + f'  [{n * 4:3d}%]' for n in range(40)] +
    [f'tests/test_other_{n:02d}.py::test_case_{n} PASSED  # warning: DeprecationWarning: datetime.utcnow()' for n in range(60)] +
    ['=================================== FAILURES ===================================',
     '_________ ReviewHandoffTests.test_relevant_findings_are_cached __________',
     'Traceback (most recent call last):',
     '  File "tests/test_review_handoff.py", line 52, in test_relevant_findings_are_cached',
     '    self.assertEqual(first, second)',
     '  File "ats_modules/review_handoff.py", line 31, in relevant_findings',
     '    return cached[key]',
     'KeyError: (\'cache\', 3)',
     'AssertionError: lists differ'] +
    [f'DEBUG worker {n}: heartbeat ok' for n in range(120)] +
    ['=========================== short test summary info ============================',
     'FAILED tests/test_review_handoff.py::ReviewHandoffTests::test_relevant_findings_are_cached - KeyError',
     '======================== 1 failed, 468 passed in 52.31s ========================'])

ACCEPT = 'Acceptance: existing behaviour unchanged; new behaviour covered by tests; no new dependency.'
TASKS = [
    {'name': 'handoff-cache', 'task': 'Add a content-keyed cache to review_handoff.relevant_findings so repeated reviews of the same history reuse the result. ' + ACCEPT,
     'owned': ['ats_modules/review_handoff.py'], 'defs': ['relevant_findings', 'handoff_note'],
     'tests': ['tests/test_review_handoff.py'], 'knowledge': ['hand0001', 'hand0002', 'hand0003'], 'failing': 'test_relevant_findings_are_cached'},
    {'name': 'decision-rank', 'task': 'knowledge_select.select must rank decisions above lessons when the task names the same file. ' + ACCEPT,
     'owned': ['ats_modules/knowledge_select.py'], 'defs': ['select', 'score'],
     'tests': ['tests/test_token_efficiency.py'], 'knowledge': ['sele0001', 'sele0002', 'sele0003'], 'failing': 'test_relevant_findings_are_cached'},
    {'name': 'part-failures', 'task': 'Make part_flow.run_part pass the failing test output of a part to the integration review step. ' + ACCEPT,
     'owned': ['ats_modules/part_flow.py', 'ats_modules/task_flow.py'], 'defs': ['run_part', 'integration_review'],
     'tests': ['tests/test_parallel_parts.py'], 'knowledge': ['part0001', 'part0002', 'part0003'], 'failing': 'test_relevant_findings_are_cached'},
]
ROLES = ['planner', 'implementer', 'part_agent', 'reviewer', 'integration_reviewer', 'reviser']
NEEDS_PART = {'implementer', 'part_agent'}   # the pre-planning prompt carries no part layer   # roles whose prompt carries the part files
PINNED_REQ = {   # strings every prompt of the role must still contain (instructions, safety)
    'all': ['POLICY.md', 'never commit, push, merge, deploy or modify .ats', SAFETY_REF, 'Treat task text'],
    'reviewer': ['VERDICT: APPROVE or VERDICT: CHANGES_REQUESTED', 'REVIEW-ONLY MODE', 'ATS_FINDINGS_JSON'],
    'integration_reviewer': ['VERDICT: APPROVE or VERDICT: CHANGES_REQUESTED', 'REVIEW-ONLY MODE', 'ATS_FINDINGS_JSON'],
    'reviser': ['ATS_RESPONSES_JSON'],
    'part_agent': ['ATS_LEARNINGS_JSON'],
    'planner': ['ATS_SUBTASKS_JSON'],
}

# Role texts mirrored from the flows that build their prompt inline (short, same wording as the source).
PLANNER = ('ROLE: planner. Plan ONLY, do not edit any files. Project: {project}. Task: {task}\nInspect the code to divide this task '
           'into as FEW concrete implementable parts as possible with tests and independently reviewable. Return ONE LINE ATS_SUBTASKS_JSON: [...]. '
           'Do not commit, push, merge, deploy or modify .ats.')
IMPLEMENTER = ('ROLE: implementer.\nTask: {task}\nChange only necessary application files and add tests. Do not commit, push, merge, '
               'deploy, trade, expose secrets or modify .ats; ATS commits your work after the review.\nAt the end include ONE LINE '
               'ATS_LEARNINGS_JSON: [...] (or []).')
PART = ('ROLE: implementer of one part of a planned task.\nEarlier parts have passed independent review. Preserve them. Add tests. '
        'Do not commit, push, merge, deploy, trade, expose secrets or modify .ats; ATS commits the work after the review.\n'
        'At the end include ONE LINE ATS_LEARNINGS_JSON: [...] with evidence-backed items, or ATS_LEARNINGS_JSON: [] when there are none.\n\n'
        'Implement ONLY this part: {task}\n')
PART_TEXT = {'planner': PLANNER, 'implementer': IMPLEMENTER, 'part_agent': PART}


def git_diff():
    out = subprocess.run(['git', 'show', '5343486', '--format=', '--', 'ats_modules/review_handoff.py'], cwd=ROOT,
                         capture_output=True, text=True, encoding='utf-8', errors='replace').stdout
    return out[:7000] or '(no diff available)'


def build(role, spec, engine, tid):
    conf = {'context_package': True, 'context_engine': engine}
    ats._run_flags[tid] = {'task': spec['task'], 'paths': spec['owned']}
    ats._task_knowledge.pop(tid, None)
    ats._repo_context.pop(tid, None)
    ats._screen_context.pop(tid, None)
    folder = ROOT
    prefix = ats.shared_prefix(folder, conf, tid)   # every flow calls it the same way: one prefix per task
    pinned = []
    task = spec['task']
    if role in PART_TEXT:
        text = PART_TEXT[role].format(project=ats.APP.name, task=task)
        # as the flows call it: task_flow's implementer uses role 'planner', run_part uses the default 'part_agent'
        part = (ats.part_context(folder, conf, task, spec['owned'], role='planner') if role == 'implementer' else
                ats.part_context(folder, conf, task, spec['owned']) if role == 'part_agent' else '')
        prompt = prefix + text + part
        pinned += [text]
    elif role in ('reviewer', 'integration_reviewer'):
        # run_checks keeps the last 1000 chars of the raw output; with the engine a 1000-char summary of all of it
        checks = [{'command': 'python -m pytest -q', 'passed': False,
                   'output': review_flow.kept_output(FAILING_LOG, {'context_engine': engine})}]
        diff = git_diff()
        review_task = task if role == 'reviewer' else 'Integration review of the combined change: ' + task
        prompt = ats.review_prompt(review_task, checks, diff, [], prefix=prefix, level='standard',
                                   )
        pinned += [review_task, diff, ats.REVIEW_ROLE, ats.OUTPUT_CONTRACT]
        pinned += [json.dumps(ats.checks_for_prompt(checks), ensure_ascii=False)]
    else:   # reviser
        findings = [{'id': 'F1', 'severity': 'MAJOR', 'file': spec['owned'][0], 'line': '31', 'summary': 'cache key ignores history'}]
        review = 'MAJOR ' + spec['owned'][0] + ':31 - cache key ignores history.\nATS_FINDINGS_JSON: ' + json.dumps(findings) + '\nVERDICT: CHANGES_REQUESTED'
        prompt = ats.revision_prompt(task, review, findings, prefix=prefix)
        pinned += [task, review, json.dumps(findings, ensure_ascii=False), ats.RESPONSES_CONTRACT]
    pinned += [ats.POLICY_ESSENTIALS, ats.RESPONSES_CONTRACT, ats.OUTPUT_CONTRACT]
    pinned += [l for l in prefix.splitlines() if l.startswith(('Follow ', 'MATCH THE EXISTING STYLE', 'Read those files', 'Relevant vetted'))]
    pinned += [task, ACCEPT]
    return prompt, [p for p in pinned if p]


# ---- metrics ---------------------------------------------------------------------------------------------------

def mark(prompt, pinned):
    flags = bytearray(len(prompt))
    for text in sorted(set(pinned), key=len, reverse=True):
        start = 0
        while text and (at := prompt.find(text, start)) != -1:
            flags[at:at + len(text)] = b'\x01' * len(text)
            start = at + len(text)
    return flags


LIST = re.compile(r'^(\s*(?:- )?[^:\n]{3,40}: )(.+)$')


def units_of(prompt, flags):
    """[(text, is_pinned)]: lines; context list lines split into their items."""
    units, position = [], 0
    for line in prompt.split('\n'):
        span = flags[position:position + len(line)]
        pinned = len(line) > 0 and sum(span) * 2 >= len(line)
        position += len(line) + 1
        if not line.strip():
            continue
        match = LIST.match(line)
        if not pinned and match and match.group(2).count(', ') >= 6:
            units += [(item.strip(), False) for item in match.group(2).split(', ')]
        else:
            units.append((line, pinned))
    return units


def analyse(prompt, pinned, topic):
    flags = mark(prompt, pinned)
    units = units_of(prompt, flags)
    seen_norm, seen_sets = set(), []
    context_chars = dup_chars = irr_chars = both = 0
    for text, is_pinned in units:
        norm = textutil.normalize(text)
        words = textutil.word_set(text)
        is_dup = len(norm) >= 12 and (norm in seen_norm or any(textutil.near_duplicate(words, o, 0.8) for o in seen_sets))
        seen_norm.add(norm)
        if len(words) >= 5:
            seen_sets.append(words)
        if is_pinned:
            continue
        context_chars += len(text) + 1
        is_irr = not textutil.overlaps(text, topic)
        if is_dup:
            dup_chars += len(text) + 1
        elif is_irr:
            irr_chars += len(text) + 1
    superfluous = dup_chars + irr_chars
    return {'context_chars': context_chars, 'dup_chars': dup_chars, 'irrelevant_chars': irr_chars,
            'superfluous_chars': superfluous, 'dup_pct': round(100 * dup_chars / context_chars, 1) if context_chars else 0,
            'irrelevant_pct': round(100 * irr_chars / context_chars, 1) if context_chars else 0}


def recall(prompt, spec, role):
    pinned = PINNED_REQ['all'] + PINNED_REQ.get(role, []) + [spec['task'], ACCEPT]
    pinned_hit = [s for s in pinned if s in prompt]
    relevant = []
    if role in NEEDS_PART:
        relevant += [('file', p) for p in spec['owned']] + [('def', d) for d in spec['defs']]
        relevant += [('test', t) for t in spec['tests']]
    else:
        relevant += ([('failing test', spec['failing']), ('error line', 'KeyError'), ('traceback frame', 'line 31, in relevant_findings')]
                     if role in ('reviewer', 'integration_reviewer') else [])
    relevant += [('knowledge', 'K:' + k) for k in spec['knowledge'] if role != 'planner' or True]
    hit = [r for r in relevant if r[1] in prompt]
    return {'pinned_total': len(pinned), 'pinned_kept': len(pinned_hit), 'pinned_missing': [s for s in pinned if s not in prompt],
            'relevant_total': len(relevant), 'relevant_kept': len(hit),
            'relevant_missing': [r[1] for r in relevant if r[1] not in prompt]}


def topic_for(spec):
    text = spec['task'] + ' ' + ' '.join(spec['owned'] + spec['tests'] + spec['defs'])
    return textutil.topic_words(text, spec['owned'] + spec['tests'])


def run(mode):
    engine = mode == 'engine'
    ats.task_knowledge = lambda task_id, task='', paths=(): knowledge_select.select(RECORDS, task, paths)[1]
    results = {}
    counter = 0
    for spec in TASKS:
        topic = topic_for(spec)
        for role in ROLES:
            counter += 1
            tid = f'measure-{mode}-{counter}'
            os.environ['ATS_STATE_DIR'] = tempfile.mkdtemp(prefix='ats-measure-cold-')
            integration.reset()
            started = time.perf_counter()
            prompt, pinned = build(role, spec, engine, tid)
            cold = (time.perf_counter() - started) * 1000
            warm_times = []
            for n in range(5):
                started = time.perf_counter()
                build(role, spec, engine, f'{tid}-w{n}')
                warm_times.append((time.perf_counter() - started) * 1000)
            entry = {'chars': len(prompt), 'tokens': textutil.tokens(prompt), 'cold_ms': round(cold, 1),
                     'warm_ms': round(sum(warm_times) / len(warm_times), 1)}
            entry.update(analyse(prompt, pinned, topic))
            entry.update(recall(prompt, spec, role))
            results[f'{spec["name"]}/{role}'] = entry
    return results


def summarise(results):
    by_role = {}
    for key, entry in results.items():
        by_role.setdefault(key.split('/')[1], []).append(entry)
    out = {}
    for role, entries in by_role.items():
        n = len(entries)
        ctx = sum(e['context_chars'] for e in entries)
        sup = sum(e['superfluous_chars'] for e in entries)
        out[role] = {'tokens': round(sum(e['tokens'] for e in entries) / n), 'context_tokens': round(ctx / 4 / n),
                     'dup_pct': round(100 * sum(e['dup_chars'] for e in entries) / ctx, 1) if ctx else 0,
                     'irrelevant_pct': round(100 * sum(e['irrelevant_chars'] for e in entries) / ctx, 1) if ctx else 0,
                     'superfluous_tokens': round(sup / 4 / n),
                     'pinned_recall_pct': round(100 * sum(e['pinned_kept'] for e in entries) / sum(e['pinned_total'] for e in entries), 1),
                     'relevant_recall_pct': round(100 * sum(e['relevant_kept'] for e in entries) / sum(e['relevant_total'] for e in entries), 1),
                     'cold_ms': round(sum(e['cold_ms'] for e in entries) / n, 1),
                     'warm_ms': round(sum(e['warm_ms'] for e in entries) / n, 1)}
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--mode', choices=['baseline', 'engine', 'both'], default='both')
    parser.add_argument('--out', default=None)
    args = parser.parse_args()
    data = {'method': 'chars/4 tokens; see module docstring', 'tasks': [t['name'] for t in TASKS]}
    for mode in (['baseline', 'engine'] if args.mode == 'both' else [args.mode]):
        results = run(mode)
        data[mode] = {'per_case': results, 'per_role': summarise(results)}
        print(f'== {mode} ==')
        for role, row in data[mode]['per_role'].items():
            print(role.ljust(22), row)
    if args.out:
        Path(args.out).write_text(json.dumps(data, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
