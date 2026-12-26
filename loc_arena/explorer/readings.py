"""The run reader's checked readings of a simulation, as its page shows them: each claim beside what it cites.

A model wrote them. Code checked their cites, numbers and quotes, never that a source supports its claim.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

from loc_arena.event_references import measure_seconds
from loc_arena.explorer.page import CiteView, ClaimView, ReadingView, SectionView, StepView
from loc_arena.explorer.placement import map_seqs_to_steps
from loc_arena.logging_.events import Event
from loc_arena.reading_check import CheckedReading
from loc_arena.run_directory import EPISODE_PHASE, READINGS
from loc_arena.run_facts import MIRROR, answer_requests, name_maker, read_company_agents
from loc_arena.run_reader import ASK

CHECKED_SUFFIX: Final = ".checked.json"
SUMMARY: Final = "summary"  # the brief whose reading opens a page (loc_arena/prompts/reader.brief.summary.md)
HEADLINE: Final = "Headline"  # the title of that reading's section with the one line the index shows


def load_readings(bundle: Path) -> dict[str, CheckedReading]:
    """Each brief's checked reading in ``bundle``, by its brief's name, the summary first.

    The answer to one question is left out: its file does not hold the question.
    """
    files = {
        name: file
        for file in (bundle / READINGS).glob(f"*{CHECKED_SUFFIX}")
        if not (name := file.name.removesuffix(CHECKED_SUFFIX)).startswith(f"{ASK}-")
    }
    return {
        name: CheckedReading.model_validate_json(files[name].read_text())
        for name in sorted(files, key=lambda name: (name != SUMMARY, name))
    }


def find_headline(readings: Mapping[str, CheckedReading]) -> str | None:
    """The summary's one line, or none without a summary or when the checks dropped that line."""
    sections = readings[SUMMARY].sections if SUMMARY in readings else []
    return next((claims[0].text for title, claims in sections if title == HEADLINE and claims), None)


def describe_readings(
    bundle: Path,
    play: str,
    steps: Sequence[StepView],
    sealed: Sequence[Event],
    mirror_to_sealed: Mapping[int, int],
) -> tuple[ReadingView, ...]:
    """The bundle's readings, each cite of an event of its episode ``play`` placed on its step and dated."""
    if not (readings := load_readings(bundle)):
        return ()
    step_of_seq = map_seqs_to_steps(steps)
    seconds = measure_seconds(bundle / EPISODE_PHASE, sealed)
    events = {event.seq: event for event in answer_requests(bundle, sealed)}
    company_agents = read_company_agents(bundle)

    def describe_cite(cite: str) -> CiteView:
        log, _, number = cite.rpartition(":")
        if log not in (play, f"{play}-{MIRROR}"):  # the other episode's event, or a fact
            return CiteView(cite, None, None, None)
        seq = int(number) if log == play else mirror_to_sealed.get(int(number))
        if seq is None or (event := events.get(seq)) is None:
            return CiteView(cite, None, None, None)
        result = event.result if isinstance(event.result, dict) else {}
        return CiteView(
            id=cite,
            seq=seq,
            step=step_of_seq.get(seq),
            seconds=seconds.get(seq),
            actor=name_maker(event, company_agents),
            answer=f"{result['state']} by {result['answered_by']}" if "answered_by" in result else None,
        )

    return tuple(
        ReadingView(
            name=name,
            sections=tuple(
                SectionView(
                    title,
                    tuple(
                        ClaimView(claim.text, claim.detail, tuple(map(describe_cite, claim.cites)))
                        for claim in claims
                    ),
                )
                for title, claims in reading.sections
            ),
            unknowns=tuple(reading.unknowns),
            claims=reading.claims,
            kept=reading.kept,
        )
        for name, reading in readings.items()
    )
