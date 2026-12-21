"""Context engine: per-role, budgeted, deduplicated context with pinned instructions.

See docs/context-engine.md. Works next to the project memory (knowledge_select) and the repository
context (context_pack); it does not replace them.
"""
from .engine import Result, Section, assemble, is_stale_line, stale_records
from .files import part_section
from .integration import build_part, build_prefix, enabled
from .logs import summarize as summarize_log
from .profiles import PROFILES, budget_tokens, profile
from .textutil import tokens

__all__ = ['Result', 'Section', 'assemble', 'is_stale_line', 'stale_records', 'part_section', 'build_part',
           'build_prefix', 'enabled', 'summarize_log', 'PROFILES', 'budget_tokens', 'profile', 'tokens']
