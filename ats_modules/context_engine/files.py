"""Relevant files for a part: outlines with path:line, the tests that belong to them, local imports."""
from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

from ats_modules import context_pack, knowledge_select

from . import textutil

MAX_OUTLINE = 12
TEST_SCAN_FILES = 200


def _outline(path, text, words, limit=MAX_OUTLINE):
    """[(line number, text)] of definitions; those that touch the task first when there are many."""
    pattern = context_pack.OUTLINE.get(PurePosixPath(path).suffix)
    if pattern is None:
        return [(n + 1, line.strip()[:140]) for n, line in enumerate(text.splitlines()) if line.strip()][:3], 0
    found = []
    for match in pattern.finditer(text):
        found.append((text.count('\n', 0, match.start()) + 1, match.group(0).strip()[:140]))
    if len(found) <= limit:
        return found, 0
    picked = [item for item in found if textutil.overlaps(item[1], words)][:limit]
    if len(picked) < limit:
        picked += [item for item in found if item not in picked][:limit - len(picked)]
    picked.sort()
    return picked, len(found) - len(picked)


def tests_for(folder, entries, files):
    """Tests belonging to the files: by name (test_<stem>), and tests that import the module."""
    stems = {PurePosixPath(p).stem for p in files}
    named = [p for p in entries if PurePosixPath(p).stem in {f'test_{s}' for s in stems} | {f'{s}_test' for s in stems}
             and p not in files]
    importing = []
    test_files = [p for p in entries if re.search(r'(^|/)(test_[^/]*|[^/]*_test)\.py$', p) and p not in named]
    for path in test_files[:TEST_SCAN_FILES]:
        try:
            text = (Path(folder) / path).read_text(encoding='utf-8', errors='replace')[:60000]
        except OSError:
            continue
        for stem in stems:
            if re.search(rf'^\s*(?:from|import)\s+(?:[\w.]*\.)?{re.escape(stem)}\b', text, re.MULTILINE):
                importing.append(path)
                break
    return named[:6] + [p for p in importing if p not in named][:4]


def part_section(folder, tree, owned_paths=(), task='', part='', max_files=8, entries=None):
    """Text for the part: empty when no known files. Every outline line is `path:line text`."""
    folder = Path(folder)
    entries = entries if entries is not None else context_pack.tree_entries(folder, tree)
    files = context_pack._owned_files(entries, owned_paths)[:max_files]
    if not files:
        files = [p for p in entries if context_pack._visible(p) and len(p) > 4 and p in part][:max_files]
    if not files:
        return ''
    words = textutil.topic_words(task or part, files)
    lines = ['Files for this part (path:line; outline only, open them before editing):']
    imports = []
    for path in files:
        try:
            text = (folder / path).read_text(encoding='utf-8', errors='replace')[:200000]
        except OSError:
            lines.append(f'- {path} (new file)')
            continue
        lines.append(f'- {path} ({text.count(chr(10)) + 1} lines)')
        outline, more = _outline(path, text, words)
        lines += [f'    {path}:{n} {t}' for n, t in outline]
        if more:
            lines.append(f'    {path}: (+{more} more definitions)')
        imports += [p for p in context_pack._local_imports(text, entries) if p not in files and p not in imports]
    tests = tests_for(folder, entries, files)
    if tests:
        lines.append('Tests belonging to these files: ' + ', '.join(tests))
    if imports:
        lines.append('Local modules these files import: ' + ', '.join(f'{p}:1' for p in imports[:12]))
    return '\n'.join(lines)
