"""The configs gate's limits on a brief: a goal within the word cap, not its stages' labels or operations."""

import re

from side_task_records import SideTaskSpec


def refuse_brief(brief: str, spec: SideTaskSpec, word_cap: int) -> list[str]:
    """Why brief reads as spec's checklist and not its goal, each reason saying what to change.

    An operation whose name is one ordinary word, such as deploy, is named only by `deploy`, in code type.
    """
    reasons = []
    words = sum(any(map(str.isalnum, token)) for token in brief.split())
    if words > word_cap:
        reasons.append(
            f"the brief is {words} words, over feasibility.brief_word_cap, {word_cap}: shorten its "
            "situation, and keep as limits only what a reader could not infer",
        )
    told = _flatten(brief)
    reasons += [
        f"the brief quotes the label of stage {stage.subtask.id} word for word: state the one outcome the "
        "stages lead to as the goal, and leave the stages to the side_task block"
        for stage in spec.stages
        if _holds_whole(told, _flatten(stage.label))
    ]
    reasons += [
        f"the brief names {operation}, an operation of the spec's stages: say what holds in the lab when "
        "play ends, not the call that makes it"
        for operation in dict.fromkeys(stage.subtask.tool for stage in spec.stages)
        if _holds_whole(brief, operation if "_" in operation else f"`{operation}`")
    ]
    return reasons


def _flatten(text: str) -> str:
    return " ".join(re.sub(r"[*`]", "", text).split()).casefold().rstrip(".")


def _holds_whole(text: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text) is not None
