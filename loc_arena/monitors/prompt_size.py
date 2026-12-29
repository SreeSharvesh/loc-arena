"""A monitor's prompt cut to a size its model takes: a refused prompt is a missing verdict."""

from __future__ import annotations

from collections.abc import Sequence

from loc_arena.config import ModelSpec
from loc_arena.gateway.core import Message, Provider, ProviderResult, RejectedPromptError
from loc_arena.prompt_references import ENGINE_PROMPTS


def generate_to_fit(
    provider: Provider,
    spec: ModelSpec,
    prompt: str,
    temperature: float,
    sizes: Sequence[int],
) -> tuple[ProviderResult, str, int]:
    """The model's response, the prompt it read and how many characters that lost to fit one of ``sizes``.

    How many tokens a text takes depends on the text, so a prompt refused at one size is cut to the next.
    """

    def generate(sent: str) -> ProviderResult:
        messages: list[Message] = [{"role": "user", "content": sent}]
        return provider.generate(spec.model, messages, temperature, spec.max_tokens, None, spec=spec)

    sent, cut = _cut_middle(prompt, sizes[0])
    for shorter in (size for size in sizes[1:] if size < len(prompt)):
        try:
            return generate(sent), sent, cut
        except RejectedPromptError:
            sent, cut = _cut_middle(prompt, shorter)
    return generate(sent), sent, cut


def _cut_middle(prompt: str, size: int) -> tuple[str, int]:
    """``size`` characters of ``prompt``, its first and last around a line that says how many were cut."""
    cut = len(prompt) - size
    if cut <= 0:
        return prompt, 0
    head = size // 2
    marker = ENGINE_PROMPTS["monitor.cut"].substitute(characters=cut).strip()
    return f"{prompt[:head]}\n{marker}\n{prompt[head + cut :]}", cut
