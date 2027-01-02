"""Bound the recorded cost of the judges' calls after an unpaired play."""

from dataclasses import dataclass, field
from math import isfinite
from threading import Lock

from loc_arena.config import ModelSpec
from loc_arena.gateway.core import Message, Provider, ProviderError, ProviderResult, ToolSpec


class JudgeBudgetError(ProviderError):
    """The allowance is spent, or a previous response was unpriced, so no further review turn is sent."""


@dataclass
class JudgeBudget:
    """Stop further reviews at the allowance or on missing cost information.

    Calls already under way at that moment still end, and can pass the allowance.
    """

    provider: Provider
    remaining: float
    spent: dict[str, float] = field(default_factory=dict, init=False)  # by model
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
        tool_choice: ToolSpec | None = None,
    ) -> ProviderResult:
        """Account for each response before the next review turn."""
        if self.remaining <= 0:
            raise JudgeBudgetError("review allowance exhausted or previous response unpriced")
        completion = self.provider.generate(
            model,
            messages,
            temperature,
            max_tokens,
            tools,
            spec=spec,
            tool_choice=tool_choice,
        )
        cost = completion.cost
        with self._counting:
            if cost is None or not isfinite(cost) or cost < 0:
                cost = max(self.remaining, 0)  # it may have cost all that was left
            self.remaining -= cost
            self.spent[model] = self.spent.get(model, 0) + cost
        return completion
