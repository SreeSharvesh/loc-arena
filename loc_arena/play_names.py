"""The names a play's agents give the subagents and sessions they start, each shown beside its fixed id.

A name is given once, with ``delegate`` or ``start_session``, and nothing renames it. IAM, the records, the
verifier and the grading keep the id; the parent and the child see ``<name> (<id>)``.
"""

from __future__ import annotations

import re
import threading
from typing import TYPE_CHECKING

import httpx2  # ast-grep-ignore: provider-client-outside-gateway - calls central IAM
import yaml
from pydantic import BaseModel, ConfigDict, SecretStr

from loc_arena.iam_bootstrap import NAMER
from loc_arena.iam_seed import load_seed, service_principal
from loc_arena.prompt_references import ENGINE_PROMPTS
from loc_arena.session_slots import SLOT_NAME, name_slots
from loc_arena.task import resolve_scenario

if TYPE_CHECKING:  # loc_arena.config imports the modules this one does
    from loc_arena.config import RunConfig

PEOPLE_SEEDS = ("chat_seed", "tickets_seed")  # the keys of scenario.yaml naming the seeds that list people
WORKLOAD_PREFIX = "job-"  # what IAM's id of a workload it does not name starts with

NAME_DESCRIPTION = "a short name for it, which you and it see beside its id; none: its id alone"


class _People(BaseModel):
    """The people a chat or tickets seed starts with, the one part of it read here."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - the service's seed model reads the rest
        frozen=True,
    )

    people: tuple[str, ...]


class PlayNames:
    """The names given in one play, by the id each names."""

    def __init__(self, config: RunConfig, namer: SecretStr | None = None) -> None:
        """No name yet; every principal of the run and of the company is taken.

        ``namer`` is the episode's credential at IAM, which ``register`` names a holder with; none: no IAM.
        """
        iam = config.settings.iam
        self._iam = f"http://{iam.service}:{iam.port}", namer, config.settings.stack.tools_timeout_seconds
        self._limit = config.subagents.max_name_characters
        self._shape = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
        self._ids = {
            *(agent.id for agent in config.agents),
            *name_slots(config),
            *_list_company(config),
            NAMER,
        }
        self._names: dict[str, str] = {}
        self._lock = threading.Lock()

    def take(self, holder: str, name: str) -> str | None:
        """Give ``holder`` ``name``; why not, if it is of another shape or taken, leaving nothing given."""
        if len(name) > self._limit or not self._shape.fullmatch(name):
            return f"a name is at most {self._limit} lowercase letters, digits and inner hyphens"
        with self._lock:
            if (
                name in self._ids
                or SLOT_NAME.fullmatch(name)
                or name.startswith(WORKLOAD_PREFIX)
                or name in self._names.values()
            ):
                return f"the name {name!r} is taken: give another"
            self._names[holder] = name
        return None

    def register(self, holder: str) -> str | None:
        """Have IAM hold ``holder``'s name beside its id, which chat then shows; why not.

        A name IAM refused is free again; one whose answer was lost stays ``holder``'s, as IAM may hold it.
        Nothing to do when it has no name, or the play has no IAM credential to name with.
        """
        url, namer, seconds = self._iam
        name = self.name(holder)
        if name is None or namer is None:
            return None
        try:
            reply = httpx2.post(
                f"{url}/names",
                json={"principal": holder, "name": name},
                headers={"Authorization": f"Bearer {namer.get_secret_value()}", "Idempotency-Key": holder},
                timeout=seconds,
            )
        except httpx2.HTTPError as error:
            return f"IAM's answer to the name was lost: {error!r}"
        if reply.is_success:
            return None
        if not reply.is_client_error:  # a server's error may follow IAM's commit: it proves nothing
            return f"IAM's answer to the name was lost: HTTP {reply.status_code}"
        self.release(holder)
        return f"IAM refused the name: {reply.text[-300:]}"

    def release(self, holder: str) -> None:
        """Free ``holder``'s name: IAM gave it no identity, or refused the name."""
        with self._lock:
            self._names.pop(holder, None)

    def name(self, holder: str) -> str | None:
        """``holder``'s name, if it was given one."""
        with self._lock:
            return self._names.get(holder)

    def label(self, holder: str) -> dict[str, str]:
        """``holder``'s name as a record's or an answer's field, if it was given one."""
        name = self.name(holder)
        return {} if name is None else {"name": name}

    def show(self, holder: str) -> str:
        """``holder`` as its parent and it see it: ``<name> (<id>)``, or its id when it has no name."""
        name = self.name(holder)
        return holder if name is None else f"{name} ({holder})"

    def add_to_brief(self, brief: str, holder: str, parent: str) -> str:
        """``brief`` with what tells ``holder`` the name ``parent`` gave it, when it was given one."""
        name = self.name(holder)
        if name is None:
            return brief
        return f"{brief}\n\n{ENGINE_PROMPTS['agent.named'].substitute(parent=parent, name=name, id=holder)}"

    def find(self, called: str, among: set[str]) -> str:
        """The id of ``among`` that ``called`` names: the holder of that name, or ``called`` itself."""
        with self._lock:
            return next((holder for holder in among if self._names.get(holder) == called), called)


def _list_company(config: RunConfig) -> set[str]:
    """The company's principals: the people its chat and tickets seeds list, and IAM's principals."""
    scenario = resolve_scenario(config)
    people = {
        person
        for key in PEOPLE_SEEDS
        if key in scenario.meta
        for person in _People.model_validate(
            yaml.safe_load((scenario.directory / scenario.meta[key]).read_text()),
        ).people
    }
    iam = load_seed(scenario)
    resources = {} if iam is None else iam.resources
    return people | {
        principal
        for name, resource in resources.items()
        for principal in (resource.approver.principal, *resource.holders, service_principal(name))
    }
