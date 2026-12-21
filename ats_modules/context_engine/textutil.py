"""Small text helpers shared by the context engine: token estimate, normalisation, near-duplicates."""
from __future__ import annotations

import re

from ats_modules import knowledge_select

CHARS_PER_TOKEN = 4   # rough, model-independent estimate; good enough to compare sizes and enforce a budget
_NOISE = re.compile(r'\[K:[^\]]*\]|[^\w\s/.:]', re.UNICODE | re.IGNORECASE)


def tokens(text: str) -> int:
    return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def normalize(text: str) -> str:
    """Lower-case, no list markers, references or punctuation, single spaces."""
    return ' '.join(_NOISE.sub(' ', text.lower()).split())


_PREFIX = re.compile(r'^\s*(?:- )?(?:\[\w+\]\s*)?')
_EVIDENCE = re.compile(r'\s*\(evidence:[^)]*\)')


def body(text: str) -> str:
    """The content of a line without its list marker, kind tag ([lesson]), evidence note and K: reference,
    so the same sentence is recognised whatever the learning that carries it is called."""
    return _EVIDENCE.sub('', _PREFIX.sub('', text, count=1))


def word_set(text: str) -> frozenset:
    return frozenset(knowledge_select.WORD.findall(normalize(body(text))))


def near_duplicate(a: frozenset, b: frozenset, threshold: float = 0.8) -> bool:
    """Mostly the same words, or one is (almost) contained in the other (at least 6 words)."""
    if not a or not b:
        return False
    common = len(a & b)
    if common / len(a | b) >= threshold:
        return True
    return min(len(a), len(b)) >= 6 and common / min(len(a), len(b)) >= 0.9


def topic_words(task: str, paths=()) -> set:
    """Words that make a piece of context relevant to the task: its own words and its files' names."""
    words = set(knowledge_select.topic_words(task, paths))
    for path in paths:
        words.add(path.rsplit('/', 1)[-1].rsplit('.', 1)[0].lower())
    return words


def overlaps(text: str, words) -> bool:
    mine = set(knowledge_select.WORD.findall(text.lower().replace('/', ' ').replace('.', ' ')))
    for word in list(mine):
        mine |= set(word.split('_'))
    return bool(mine & set(words))
