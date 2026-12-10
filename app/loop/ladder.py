"""Level ladder for the rule-based vs. LLM-based study.

The ladder is an ordered list of instruction versions, most detailed first. The decider (rule engine
or LLM) only decides WHEN to move one level up; it never writes instruction text. Both groups
therefore see exactly the same instructions, and only the timing of the change differs.

Interim source: the ladder is built from the base set in code, without any LLM:
    level 0 = base set (one step per pick and per place)
    level 1 = each pick combined with its place
    level 2 = additionally consecutive identical parts combined ("2x: ...")
A level whose steps equal the previous level is skipped. The pre-made level files (supervisor's
format, 4 levels) will replace this builder once they exist.
"""
from __future__ import annotations

from typing import Optional

from app.models import InstructionSet, ParticipantRequest

DECIDERS: tuple[str, ...] = ("participant", "rules", "llm")
AUTO_DECIDERS: tuple[str, ...] = ("rules", "llm")


def build_ladder(base: InstructionSet, templates, max_chars: int,
                 descriptions: Optional[dict[str, str]] = None) -> list[InstructionSet]:
    """Base set plus its compact versions, deterministic and validated like any generated version."""
    from app.llm.mock_client import MockLLMClient     # code-only generator (no model, no network)
    from app.loop.controller import generation_job    # imported here: controller imports this module

    levels = [base]
    request = ParticipantRequest(direction="compress")
    for merge_level in (1, 2):
        target = base.settings.model_copy(update={"merge_level": merge_level})
        res = generation_job(MockLLMClient(), templates, base, target, [], request, len(levels), 0, max_chars,
                             descriptions or {}, 0)
        new: Optional[InstructionSet] = res["set"]
        if new is None:
            errors = [e for r in res["records"] for e in r.validation.errors]
            raise ValueError(f"level ladder: merge level {merge_level} could not be built: {errors}")
        if _grouping(new) != _grouping(levels[-1]):
            levels.append(new)
    return levels


def _grouping(iset: InstructionSet) -> list[list[int]]:
    """Which base steps each step covers (two levels with the same grouping are the same level)."""
    return [list(s.covered()) for s in iset.steps]
