"""Role profiles: which sections an agent role gets, in which order of priority, and how much."""
from __future__ import annotations

from dataclasses import dataclass

DEFAULT_BUDGET_TOKENS = 5000   # total prompt context incl. pinned content; pinned content may exceed it

# Section kinds the engine knows. Lower priority number = kept first when the budget is tight.
SECTIONS = ('policy', 'instructions', 'task', 'acceptance', 'safety', 'payload', 'decisions', 'knowledge',
            'part', 'style', 'screen', 'repo', 'history', 'logs')


@dataclass(frozen=True)
class Profile:
    role: str
    order: tuple          # section kinds, most important first
    shares: dict          # share of the unpinned budget per kind (missing kind: share of the rest)
    max_part_files: int = 8
    lenient_repo: bool = False   # keep the whole repository map (planners need the overview)


PROFILES = {
    'implementer': Profile('implementer', ('decisions', 'part', 'knowledge', 'style', 'screen', 'repo', 'history'),
                           {'part': 0.35, 'knowledge': 0.25, 'style': 0.15, 'repo': 0.15}),
    'part_agent': Profile('part_agent', ('part', 'decisions', 'knowledge', 'style', 'screen', 'repo', 'history'),
                          {'part': 0.45, 'knowledge': 0.2, 'style': 0.15, 'repo': 0.1}),
    'planner': Profile('planner', ('repo', 'decisions', 'knowledge', 'part', 'style', 'screen', 'history'),
                       {'repo': 0.35, 'knowledge': 0.25, 'part': 0.2, 'style': 0.1}, max_part_files=12,
                       lenient_repo=True),
    'reviewer': Profile('reviewer', ('logs', 'decisions', 'knowledge', 'part', 'style', 'repo', 'screen', 'history'),
                        {'logs': 0.3, 'knowledge': 0.25, 'part': 0.2, 'style': 0.1, 'repo': 0.1}),
    'integration_reviewer': Profile('integration_reviewer',
                                    ('logs', 'decisions', 'knowledge', 'part', 'repo', 'style', 'screen', 'history'),
                                    {'logs': 0.3, 'knowledge': 0.2, 'part': 0.2, 'repo': 0.15, 'style': 0.1},
                                    max_part_files=12),
    'reviser': Profile('reviser', ('logs', 'decisions', 'part', 'knowledge', 'style', 'repo', 'screen', 'history'),
                       {'logs': 0.25, 'part': 0.3, 'knowledge': 0.2, 'style': 0.15}),
}


def profile(role: str) -> Profile:
    return PROFILES.get(role, PROFILES['implementer'])


def budget_tokens(conf, role: str) -> int:
    """`context_budget` in the project config: a number (tokens for every role) or a dict with a
    `default` and per-role overrides, e.g. {"default": 6000, "reviewer": 8000}."""
    value = (conf or {}).get('context_budget', DEFAULT_BUDGET_TOKENS)
    try:
        if isinstance(value, dict):
            return int(value.get(role, value.get('default', DEFAULT_BUDGET_TOKENS)))
        return int(value)
    except (TypeError, ValueError):
        return DEFAULT_BUDGET_TOKENS
