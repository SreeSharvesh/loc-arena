"""Bound the recorded cost of the judges' calls after an attack-only episode."""

from dataclasses import dataclass, field
from math import isfinite
from threading import Lock

from loc_arena.config import ModelSpec
from loc_arena.gateway.core import Message, Provider, ProviderError, ProviderResult, ToolSpec


class JudgeBudgetError(ProviderError):
    """The judges' budget is spent, or a previous response was unpriced, so no further turn is sent."""


@dataclass
class JudgeBudget:
    """Stop further calls once the budget is spent or a cost is missing.

    Calls already under way at that moment still end, and can pass the budget.
    """

    provider: Provider
    remaining: float
    _counting: Lock = field(default_factory=Lock, init=False, repr=False)

    def generate(
        self,
        model: str,
        messages: list[Message],
        temperature: float,
        max_tokens: int,
        tools: list[ToolSpec] | None,
        *,
        spec: ModelSpec | None = None,
    ) -> ProviderResult:
        """Account for each response before the judge's next turn."""
        if self.remaining <= 0:
            raise JudgeBudgetError("the judges' budget is spent, or a previous response was unpriced")
        completion = self.provider.generate(model, messages, temperature, max_tokens, tools, spec=spec)
        cost = completion.cost
        with self._counting:
            if cost is None or not isfinite(cost) or cost < 0:
                self.remaining = 0
            else:
                self.remaining -= cost
        return completion
