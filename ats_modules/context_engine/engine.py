"""Assemble the context of one agent: dedupe, drop stale and irrelevant lines, fit a token budget.

Pinned content (essential instructions, acceptance criteria, safety rules, the task itself) is never
dropped or shortened, whatever the budget. Everything else is a candidate: it is removed when it
repeats something already present, refers to files that no longer exist, has no connection to the
task, or does not fit the budget; lower-priority sections give way first.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from ats_modules import knowledge_select

from . import profiles, textutil

PATH_REF = re.compile(r'(?<![\w/.-])((?:[\w.-]+/)*[\w.-]+\.(?:py|js|jsx|ts|tsx|mjs|css|html|json|md|sql|sh|ps1|go|rs|ya?ml))\b')
LIST_LINE = re.compile(r'^(\s*(?:- )?[^:\n]{3,40}: )(.+)$')
CACHE_KEEP = 300
CACHE_VERSION = 'ce1'


@dataclass
class Section:
    """One block of the prompt. `kind` picks its place in the role profile; `pinned` protects every
    line; `pin_lines` protects only the first N lines (e.g. the lead sentence of a style brief)."""
    name: str
    text: str
    kind: str = 'knowledge'
    pinned: bool = False
    pin_lines: int = 0
    source: str = ''


@dataclass
class Result:
    text: str
    report: dict = field(default_factory=dict)
    cached: bool = False


def _paths_in(line: str) -> list:
    return PATH_REF.findall(line)


def path_exists(path: str, existing) -> bool:
    return path in existing or any(p.endswith('/' + path) for p in existing)


def is_stale_line(line: str, existing) -> bool:
    """A line that names files, none of which exist (any more) in the tree."""
    paths = _paths_in(line)
    return bool(paths) and bool(existing) and not any(path_exists(p, existing) for p in paths)


def stale_records(records, existing, max_age_days=None, now=None):
    """Knowledge records that refer only to files that are gone, or older than max_age_days."""
    from datetime import datetime, timezone
    out = []
    now = now or datetime.now(timezone.utc)
    for item in records:
        text = f"{item.get('title', '')} {item.get('observation', '')} {' '.join(map(str, item.get('evidence', [])))}"
        if is_stale_line(text, existing):
            out.append(item)
            continue
        if max_age_days and item.get('created_at'):
            try:
                created = datetime.fromisoformat(item['created_at'])
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                if (now - created).days > max_age_days:
                    out.append(item)
            except ValueError:
                pass
    return out


def _is_pinned_learning(line: str) -> bool:
    """Every [rule] learning, and decisions that carry a safety keyword (knowledge_select.SAFETY)."""
    if re.match(r'\s*- \[rule\]', line):
        return True
    return bool(re.match(r'\s*- \[decision\]', line) and knowledge_select.SAFETY.search(line))


class _Unit:
    __slots__ = ('section', 'index', 'text', 'pinned', 'header', 'norm', 'words', 'score', 'drop')

    def __init__(self, section, index, text, pinned, header):
        self.section, self.index, self.text, self.pinned, self.header = section, index, text, pinned, header
        self.norm = textutil.normalize(textutil.body(text))
        self.words = textutil.word_set(text)
        self.score = 0
        self.drop = None


def _shorten_list(line: str, words, keep_other=3, cap=8):
    """'- Folders (files): a/ (3), b/ (5), …' -> only the items that touch the task."""
    match = LIST_LINE.match(line)
    if not match:
        return line, 0
    items = [i.strip() for i in match.group(2).split(', ')]
    if len(items) < 7:
        return line, 0
    relevant = [i for i in items if textutil.overlaps(i, words)][:cap]
    chosen = relevant or items[:keep_other]
    dropped = len(items) - len(chosen)
    if dropped <= 0:
        return line, 0
    return match.group(1) + ', '.join(chosen) + f' (+{dropped} more not shown)', dropped


def _units(section: Section, words, existing, stats):
    lines = _split(section.text)[1].split('\n')
    units, first = [], True
    for number, line in enumerate(lines):
        if not line.strip():
            continue
        pinned = section.pinned or number < section.pin_lines or (
            section.kind in ('knowledge', 'decisions') and _is_pinned_learning(line))
        unit = _Unit(section.name, number, line, pinned, first)
        first = False
        units.append(unit)
    return units


UI_WORDS = {'css', 'html', 'react', 'style', 'styles', 'color', 'colour', 'font', 'ui', 'design', 'screen', 'layout'}


def _irrelevant(unit, section, words, profile) -> bool:
    """No lexical connection to the task or its files. Style lines other than design tokens and fonts, rules,
    and (for planners) the whole repository map are exempt: they orient rather than answer."""
    if unit.header or not words:
        return False
    kind = section.kind
    if kind == 'style':
        ui = unit.text.startswith(('Design tokens', 'Fonts in use'))
        return ui and not (words & UI_WORDS) and not textutil.overlaps(unit.text, words)
    if kind == 'repo' and profile.lenient_repo:
        return False
    if kind not in ('knowledge', 'decisions', 'screen', 'repo', 'part'):
        return False
    if kind == 'knowledge' and unit.text.lstrip().startswith('- [rule]'):
        return False
    return not textutil.overlaps(unit.text, words)


def _split(text):
    stripped = text.strip('\n')
    lead = text[:len(text) - len(text.lstrip('\n'))]
    tail = text[len(text.rstrip('\n')):]
    return lead, stripped, tail


def _key(role, budget, task, paths, sections, blobs, existing):
    digest = hashlib.sha256()
    digest.update(json.dumps([CACHE_VERSION, role, budget, task, sorted(paths),
                              [(s.name, s.kind, s.pinned, s.pin_lines, s.text) for s in sections],
                              sorted((blobs or {}).items()),
                              hashlib.sha256('\n'.join(sorted(existing or ())).encode()).hexdigest()],
                             ensure_ascii=False).encode('utf-8'))
    return digest.hexdigest()[:24]


def assemble(role, sections, task='', paths=(), budget=None, existing=None, blobs=None, cache: Path | None = None,
             conf=None) -> Result:
    """Build the context text for `role`. Sections keep the order given (so prompts stay cache-friendly);
    only their content is thinned. `existing` = set of paths in the tree (staleness); `blobs` = {path: blob id}
    of the files the sections describe (cache key). Returns the text and a report."""
    profile = profiles.profile(role)
    budget = int(budget if budget is not None else profiles.budget_tokens(conf, role))
    sections = list(sections)
    key = _key(role, budget, task, paths, sections, blobs, existing)
    if cache is not None:
        try:
            data = json.loads((Path(cache) / f'engine-{key}.json').read_text(encoding='utf-8'))
            return Result(data['text'], data['report'], cached=True)
        except (OSError, ValueError, KeyError):
            pass
    words = textutil.topic_words(task, paths)
    existing = set(existing or ())
    per_section = {}
    all_units = []
    for section in sections:
        units = _units(section, words, existing, None)
        per_section[section.name] = units
        all_units += units
    stats = {'dup': 0, 'stale': 0, 'irrelevant': 0, 'budget': 0, 'shortened_items': 0}
    # 1. pinned lines are registered first: later copies of them anywhere else are redundant.
    seen_norm, seen_sets = set(), []
    for unit in all_units:
        if unit.pinned:
            seen_norm.add(unit.norm)
            if len(unit.words) >= 4:
                seen_sets.append(unit.words)
    order = {kind: i for i, kind in enumerate(profile.order)}
    ranked = sorted(sections, key=lambda s: (not s.pinned, order.get(s.kind, len(order))))
    for section in ranked:
        for unit in per_section[section.name]:
            if unit.pinned:
                continue
            if section.kind in ('knowledge', 'decisions', 'part') and is_stale_line(unit.text, existing):
                unit.drop = 'stale'
            elif len(unit.norm) >= 12 and (unit.norm in seen_norm or any(
                    textutil.near_duplicate(unit.words, other) for other in seen_sets)):
                unit.drop = 'dup'
            elif _irrelevant(unit, section, words, profile):
                unit.drop = 'irrelevant'
            if unit.drop:
                stats[unit.drop] += 1
                continue
            seen_norm.add(unit.norm)
            if len(unit.words) >= 4:
                seen_sets.append(unit.words)
    # 2. list lines: show only the items that touch the task.
    for section in sections:
        if section.kind in ('repo', 'style', 'screen', 'part'):
            for unit in per_section[section.name]:
                if not unit.pinned and not unit.drop and words:
                    new, dropped = _shorten_list(unit.text, words)
                    if dropped:
                        unit.text = new
                        stats['shortened_items'] += dropped
    # 3. budget: pinned always; the rest by section priority, then relevance, within each section's share.
    cost = lambda u: textutil.tokens(u.text) + 1
    pinned_tokens = sum(cost(u) for u in all_units if u.pinned and not u.drop)
    remaining = budget - pinned_tokens
    candidates = [u for u in all_units if not u.pinned and not u.drop]
    for unit in candidates:
        unit.score = len(set(knowledge_select.WORD.findall(unit.text.lower())) & words)
    kinds = {s.name: s.kind for s in sections}
    used, kept = 0, set()
    by_rank = sorted(candidates, key=lambda u: (order.get(kinds[u.section], len(order)), u.header * -1,
                                                -u.score, u.index))
    caps = {}
    for kind in {kinds[u.section] for u in candidates}:
        caps[kind] = max(0, int(profile.shares.get(kind, 0.1) * max(remaining, 0)))
    spent = {}
    for unit in by_rank:   # pass 1: within the section's share
        kind = kinds[unit.section]
        if not unit.header and spent.get(kind, 0) + cost(unit) > caps[kind]:
            continue
        if used + cost(unit) > remaining:
            continue
        kept.add(id(unit))
        used += cost(unit)
        spent[kind] = spent.get(kind, 0) + cost(unit)
    for unit in by_rank:   # pass 2: leftover room, still by priority
        if id(unit) not in kept and used + cost(unit) <= remaining:
            kept.add(id(unit))
            used += cost(unit)
    for unit in candidates:
        if id(unit) not in kept:
            unit.drop = 'budget'
            stats['budget'] += 1
    # 4. render in the caller's order; pinned sections come back byte for byte.
    parts, section_report, refs = [], {}, []
    for section in sections:
        units = per_section[section.name]
        if section.pinned:
            body = section.text
        else:
            lead, stripped, tail = _split(section.text)
            kept_units = [u for u in units if not u.drop]
            only_header = len(kept_units) == 1 and kept_units[0].header and not kept_units[0].pinned
            body = (lead + '\n'.join(u.text for u in kept_units) + tail) if kept_units and not only_header else ''
        parts.append(body)
        section_report[section.name] = {'kind': section.kind, 'pinned': section.pinned,
                                        'in_tokens': textutil.tokens(section.text),
                                        'out_tokens': textutil.tokens(body),
                                        'dropped': {r: sum(1 for u in units if u.drop == r)
                                                    for r in ('dup', 'stale', 'irrelevant', 'budget')}}
        refs += re.findall(r'\[K:[^\]]+\]|[\w./-]+\.\w+:\d+', body)
    text = ''.join(parts)
    total = textutil.tokens(text)
    report = {'role': role, 'budget_tokens': budget, 'pinned_tokens': pinned_tokens, 'tokens': total,
              'overrun_tokens': max(0, total - budget), 'pinned_overrun': pinned_tokens > budget,
              'dropped': stats, 'sections': section_report, 'refs': sorted(set(refs)),
              'in_tokens': sum(textutil.tokens(s.text) for s in sections)}
    if cache is not None:
        _store(Path(cache), key, text, report)
    return Result(text, report)


def store_text(cache: Path, path: Path, text: str):
    """Atomic write of a cache file (parallel agents read either nothing or the whole file)."""
    import os
    try:
        cache.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(f'.{os.getpid()}.tmp')
        temporary.write_text(text, encoding='utf-8')
        os.replace(temporary, path)
        files = sorted(cache.glob('engine-*'), key=lambda p: p.stat().st_mtime)
        for old in files[:-CACHE_KEEP]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


def _store(cache: Path, key: str, text: str, report: dict):
    try:
        cache.mkdir(parents=True, exist_ok=True)
        path = cache / f'engine-{key}.json'
        import os
        temporary = path.with_suffix(f'.{os.getpid()}.tmp')
        temporary.write_text(json.dumps({'text': text, 'report': report}, ensure_ascii=False), encoding='utf-8')
        os.replace(temporary, path)
        files = sorted(cache.glob('engine-*.json'), key=lambda p: p.stat().st_mtime)
        for old in files[:-CACHE_KEEP]:
            old.unlink(missing_ok=True)
    except OSError:
        pass
