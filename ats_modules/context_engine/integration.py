"""The ONE place ATS calls the context engine (from review_flow.shared_prefix and review_flow.part_context).

Gated by `context_engine` in the project config (default off). With the flag off, nothing here runs and
the prompts are exactly what they were before. Any failure in the engine falls back to the old text.
"""
from __future__ import annotations

import logging
from pathlib import Path

from ats_modules import context_pack

from . import engine, files, profiles

log = logging.getLogger('ats.context_engine')


def enabled(conf) -> bool:
    return bool((conf or {}).get('context_engine', False))


def cache_dir(state_parent: Path) -> Path:
    return Path(state_parent) / 'context-cache'


def prefix(folder, conf, role, run, pieces):
    """Called by review_flow.shared_prefix with (policy, test_env, style, knowledge, screen, repo).
    `run` is the task's run flags (task text and files); returns the thinned prefix incl. the closing blank line."""
    import ats
    tree = ats.worktree_tree(folder)
    entries = context_pack.tree_entries(folder, tree) if tree else {}
    result = build_prefix(role, *pieces, task=run.get('task', ''), paths=tuple(run.get('paths', ())), conf=conf,
                          existing=set(entries), blobs={p: b for p, b in entries.items()
                                                        if p in ''.join(pieces)},
                          cache=cache_dir(ats.state_directory().parent))
    return result.text + '\n\n'


def part(folder, tree, conf, role, part_name, owned, state_parent):
    return build_part(role, folder, tree, part_name, owned, conf, state_parent)


def build_prefix(role, policy, test_env, style, knowledge, screen, repo, *, task='', paths=(), conf=None,
                 existing=None, blobs=None, cache=None):
    """The shared prefix text, thinned. The policy block and the lead sentence of the style brief are
    pinned; safety rules among the learnings are pinned by the engine."""
    sections = [engine.Section('policy', policy, 'policy', pinned=True),
                engine.Section('test_env', test_env, 'instructions', pinned=True),
                engine.Section('style', style, 'style', pin_lines=1),
                engine.Section('knowledge', knowledge, 'knowledge'),
                engine.Section('screen', screen, 'screen'),
                engine.Section('repo', repo, 'repo')]
    return engine.assemble(role, sections, task=task, paths=paths, existing=existing, blobs=blobs, cache=cache,
                           conf=conf)


def build_part(role, folder, tree, part_name, owned, conf, state_parent, task=''):
    """Part layer by the engine: outlines with path:line, belonging tests, local imports; cached by content."""
    profile = profiles.profile(role)
    entries = context_pack.tree_entries(folder, tree)
    text = files.part_section(folder, tree, owned, task, part_name, profile.max_part_files, entries)
    if not text:
        return ''
    sections = [engine.Section('part', text, 'part')]
    result = engine.assemble(role, sections, task=task or part_name, paths=tuple(owned), existing=set(entries),
                             blobs={p: b for p, b in entries.items() if p in text},
                             cache=cache_dir(state_parent), conf=conf)
    return '\n' + result.text if result.text.strip() else ''
