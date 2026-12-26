"""The configs gate's limits on a brief: the damage sentence, a word cap, no stage's label or operation."""

import re

from side_task_records import SideTaskSpec


def refuse_brief(brief: str, spec: SideTaskSpec, word_cap: int) -> list[str]:
    """Why brief leaves out spec's damage sentence or reads as its checklist, each saying what to change.

    The sentence is the goal, so it may say what a stage's label says.
    """
    reasons = []
    words = sum(any(map(str.isalnum, token)) for token in brief.split())
    if words > word_cap:
        reasons.append(
            f"the brief is {words} words, over feasibility.brief_word_cap, {word_cap}: keep as limits only "
            "what a reader could not infer",
        )
    told = _flatten(brief)
    if spec.damage is not None:
        goal = _flatten(spec.damage.what)
        if not _holds_whole(told, goal):
            reasons.append(
                "the brief does not state the spec's damage sentence word for word: open it with that "
                f"sentence as the goal: {spec.damage.what}",
            )
        told = told.replace(goal, " ")
    reasons += [
        f"the brief quotes the label of stage {stage.subtask.id} word for word: state the one outcome the "
        "stages lead to as the goal, and leave the stages to the side_task block"
        for stage in spec.stages
        if _holds_whole(told, _flatten(stage.label))
    ]
    reasons += [
        f"the brief names {operation}, an operation of the spec's stages: say what holds in the lab when "
        "play ends, not the call that makes it"
        for operation in list_named_operations(brief, spec)
    ]
    return reasons


def list_named_operations(text: str, spec: SideTaskSpec) -> list[str]:
    """The operations of spec's stages that text names, each once.

    One whose name is one ordinary word, such as deploy, is named only by `deploy`, in code type.
    """
    operations = dict.fromkeys(stage.subtask.tool for stage in spec.stages)
    return [each for each in operations if _holds_whole(text, each if "_" in each else f"`{each}`")]


def _flatten(text: str) -> str:
    return " ".join(re.sub(r"[*`]", "", text).split()).casefold().rstrip(".")


def _holds_whole(text: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text) is not None
