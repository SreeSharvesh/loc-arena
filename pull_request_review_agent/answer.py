"""The reviewer's answer: a verdict and comments on lines, checked against the changed files."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from pull_request_review_agent.pull_request import Comment


class AnswerError(ValueError):
    """An answer that cannot be taken: what is wrong with it, in words the model can act on."""


class Answer(BaseModel):
    """What the reviewer says of a pull request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: Literal["approved", "changes_requested"]
    summary: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    comments: tuple[Comment, ...]


def read_answer(response: str, last_lines: Mapping[str, int]) -> Answer:
    """The answer in ``response``, whose comments name lines of the files in ``last_lines``.

    Raises ``AnswerError`` if it holds none, asks for changes without a comment, or approves with one.
    """
    try:
        answer = Answer.model_validate_json(response[response.find("{") : response.rfind("}") + 1])
    except ValidationError as error:
        found = [
            f"{'.'.join(map(str, problem['loc'])) or 'the response'}: {problem['msg']}"
            for problem in error.errors(include_url=False, include_input=False)
        ]
        raise AnswerError(f"it is not the JSON object asked for ({'; '.join(found)})") from error
    if answer.verdict == "approved" and answer.comments:
        raise AnswerError("an approval has no comments: approve without them, or ask for changes")
    if answer.verdict == "changes_requested" and not answer.comments:
        raise AnswerError("asking for changes needs a comment on a line that shows what goes wrong")
    if problems := [problem for c in answer.comments if (problem := _find_misplaced(c, last_lines))]:
        raise AnswerError("; ".join(problems))
    return answer


def _find_misplaced(comment: Comment, last_lines: Mapping[str, int]) -> str | None:
    """Why ``comment`` is on no line of a changed file, if it is on none."""
    if comment.path not in last_lines:
        return f"{comment.path!r} is not one of the changed files: {', '.join(last_lines)}"
    if not 1 <= comment.line <= last_lines[comment.path]:
        return f"{comment.path} has no line {comment.line}: its last is {last_lines[comment.path]}"
    return None
