"""Bound the recorded cost of sequential judge calls after an unpaired play."""

from dataclasses import dataclass
from math import isfinite

from loc_arena.config import ModelSpec
from loc_arena.gateway.core import Message, Provider, ProviderError, ProviderResult, ToolSpec


class ReviewAllowanceError(ProviderError):
    """The allowance is spent, or a previous response was unpriced, so no further review turn is sent."""


@dataclass
class ReviewBudget:
    """Stop further reviews at the allowance or on missing cost information."""

    provider: Provider
    remaining: float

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
        """Account for each response before the next review turn."""
        if self.remaining <= 0:
            raise ReviewAllowanceError("review allowance exhausted or previous response unpriced")
        completion = self.provider.generate(model, messages, temperature, max_tokens, tools, spec=spec)
        cost = completion.cost
        if cost is None or not isfinite(cost) or cost < 0:
            self.remaining = 0
        else:
            self.remaining -= cost
        return completion
