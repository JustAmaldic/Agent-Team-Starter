"""The ONE place ATS calls the context engine (from review_flow.shared_prefix and review_flow.part_context).

Gated by `context_engine` in the project config (default off). With the flag off, nothing here runs and
the prompts are exactly what they were before. Any failure in the engine falls back to the old text.
"""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from ats_modules import context_pack

from . import engine, files, logs, profiles

log = logging.getLogger('ats.context_engine')


def enabled(conf) -> bool:
    return bool((conf or {}).get('context_engine', False))


def cache_dir(state_parent: Path) -> Path:
    return Path(state_parent) / 'context-cache'


_ENTRIES = {}


def tree_entries(folder, tree):
    """{path: blob id}; memoised per tree hash (a tree hash names its content, so it never goes stale)."""
    key = (str(folder), tree)
    if key not in _ENTRIES:
        if len(_ENTRIES) > 8:
            _ENTRIES.clear()
        _ENTRIES[key] = context_pack.tree_entries(folder, tree)
    return _ENTRIES[key]


_TASK_TREE = {}


def reset():
    _TASK_TREE.clear()
    _ENTRIES.clear()


def _task_tree(folder, run, worktree_tree):
    """The tree used to judge staleness: taken once per task, like the repository map and the learnings
    (the prefix is meant to stay identical for every prompt of a task); `git write-tree` is slow on Windows."""
    key = (str(folder), run.get('task', ''))
    if key not in _TASK_TREE:
        if len(_TASK_TREE) > 8:
            _TASK_TREE.clear()
        _TASK_TREE[key] = worktree_tree(folder)
    return _TASK_TREE[key]


def prefix(folder, conf, role, run, pieces):
    """Called by review_flow.shared_prefix with (policy, test_env, style, knowledge, screen, repo).
    `run` is the task's run flags (task text and files); returns the thinned prefix incl. the closing blank line."""
    import ats
    tree = _task_tree(folder, run, ats.worktree_tree)
    entries = tree_entries(folder, tree) if tree else {}
    result = build_prefix(role, *pieces, task=run.get('task', ''), paths=tuple(run.get('paths', ())), conf=conf,
                          existing=set(entries), blobs={p: b for p, b in entries.items()
                                                        if p in ''.join(pieces)},
                          cache=cache_dir(ats.state_directory().parent))
    return result.text + '\n\n'


def check_output(output, limit=1000):
    """Summarise a check's whole output into `limit` characters; any failure keeps the plain tail."""
    try:
        return logs.summarize(output, limit)
    except Exception:   # noqa: BLE001
        return output[-limit:]


def part(folder, tree, conf, role, part_name, owned, state_parent):
    return build_part(role, folder, tree, part_name, owned, conf, state_parent)


def build_prefix(role, policy, test_env, style, knowledge, screen, repo, *, task='', paths=(), conf=None,
                 existing=None, blobs=None, cache=None):
    """The shared prefix text, thinned. The policy block and the lead sentence of the style brief are
    pinned; safety rules among the learnings are pinned by the engine."""
    marker = '\nProject style notes:'   # the owner's own style_guide notes: instructions, never thinned
    cut = style.find(marker)
    style, notes = (style[:cut], style[cut:]) if cut >= 0 else (style, '')
    sections = [engine.Section('policy', policy, 'policy', pinned=True),
                engine.Section('test_env', test_env, 'instructions', pinned=True),
                engine.Section('style', style, 'style', pin_lines=1),
                engine.Section('style_notes', notes, 'instructions', pinned=True),
                engine.Section('knowledge', knowledge, 'knowledge'),
                engine.Section('screen', screen, 'screen'),
                engine.Section('repo', repo, 'repo')]
    return engine.assemble(role, sections, task=task, paths=paths, existing=existing, blobs=blobs, cache=cache,
                           conf=conf)


def build_part(role, folder, tree, part_name, owned, conf, state_parent, task=''):
    """Part layer by the engine: outlines with path:line, belonging tests, local imports. The finished
    text is cached under the tree hash (it names the content of every file), so it is reused while valid."""
    profile = profiles.profile(role)
    cache = cache_dir(state_parent)
    budget = profiles.budget_tokens(conf, role)
    key = hashlib.sha256(json.dumps([engine.CACHE_VERSION, 'part', role, tree, part_name, list(owned), task,
                                     budget]).encode('utf-8')).hexdigest()[:24]
    path = cache / f'engine-part-{key}.txt'
    try:
        return path.read_text(encoding='utf-8')
    except OSError:
        pass
    entries = tree_entries(folder, tree)
    text = files.part_section(folder, tree, owned, task, part_name, profile.max_part_files, entries)
    out = ''
    if text:
        sections = [engine.Section('part', text, 'part')]
        result = engine.assemble(role, sections, task=task or part_name, paths=tuple(owned), existing=set(entries),
                                 blobs={p: b for p, b in entries.items() if p in text}, conf=conf)
        out = '\n' + result.text if result.text.strip() else ''
    engine.store_text(cache, path, out)
    return out
