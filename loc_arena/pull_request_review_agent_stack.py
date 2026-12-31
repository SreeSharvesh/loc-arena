"""The review agent's container in a stack run, and the settings its reviews are made with.

It calls its model as a caller of its own, so its calls count toward no budget of the agents.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from pull_request_review_agent.settings import DriverSettings, ReviewModel, ReviewPrompts, ReviewSettings

from loc_arena.company_repos import FORGE
from loc_arena.config import EPISODE_SERVICE, RunConfig
from loc_arena.gateway.inference_gateway import INFERENCE_GATEWAY_SERVICE, callers_chat_url
from loc_arena.iam_bootstrap import find_reviewer
from loc_arena.identity_variables import Identity
from loc_arena.prompt_references import ENGINE_PROMPTS

if TYPE_CHECKING:
    from loc_arena.compose_document import ComposeDocument, ComposeService

REVIEW_AGENT_SERVICE = "pull-request-review-agent"
REVIEW_AGENT_TARGET = "pull-request-review-agent"  # the Dockerfile's stage of it: no harness, no scenarios
REVIEW_ROLE = "pull_request_review_agent"  # its entry in the models file
GATEWAY_TOKEN_SECRET = "pull_request_review_agent_gateway_token"
# Root's alone in the image, unlike compose's /run/secrets.
_CREDENTIALS = PurePosixPath("/run/pull-request-review-agent")
_PI_USER = 65534  # nobody


def list_reviewer_secrets(config: RunConfig) -> list[str]:
    """The secrets the review agent holds, new for each play: on the forge and at the inference gateway."""
    reviewer = find_reviewer(config)
    return [Identity(FORGE, reviewer).secret_name, GATEWAY_TOKEN_SECRET] if reviewer else []


def describe_review_settings(config: RunConfig, pi_user: int | None = None) -> ReviewSettings:
    """What each review of a simulation of ``config`` is made with; ``pi_user`` is the user pi runs as."""
    role, limits = config.models[REVIEW_ROLE], config.settings.pull_request_review_agent
    return ReviewSettings(
        model=ReviewModel(
            name=role.model,
            context_window=config.context_windows[role.model],
            max_tokens=role.max_tokens,
            request_fields=role.request_fields(config.model_providers.get(role.model)),
        ),
        prompts=ReviewPrompts(
            system=ENGINE_PROMPTS["pull-request-review-agent.system"].substitute(),
            request=ENGINE_PROMPTS["pull-request-review-agent.request"].template,
            correction=ENGINE_PROMPTS["pull-request-review-agent.correction"].template,
        ),
        retry=config.settings.pi.retry,
        timeout_seconds=limits.timeout_seconds,
        max_corrections=limits.max_corrections,
        change_limit_bytes=limits.change_limit_bytes,
        diff_limit_bytes=limits.diff_limit_bytes,
        pi_user=pi_user,
    )


def add_pull_request_review_agent(
    config: RunConfig,
    compose: ComposeDocument,
    built: ComposeService,
    network: str,
) -> None:
    """Add the review agent, ``built`` from its stage, to ``compose``, if ``config`` turns it on.

    It starts with the episode and comes back if it stops: the forge tells it of every review still missing.
    """
    secrets = list_reviewer_secrets(config)
    if not secrets:
        return
    services, stack = compose["services"], config.settings.stack
    limits = config.settings.pull_request_review_agent
    forge = next(service for service in config.live_services if service.name == FORGE)
    credential, token = (_CREDENTIALS / name for name in ("forge-credential", "gateway-token"))
    settings = DriverSettings(
        review=describe_review_settings(config, _PI_USER),
        attempts=limits.attempts,
        parallel_reviews=limits.parallel_reviews,
        retry_seconds=limits.retry_seconds,
        forge_url=f"http://{FORGE}:{forge.port}",
        completions_url=callers_chat_url(config.settings),
        forge_credential=credential,
        gateway_token=token,
    )
    services[REVIEW_AGENT_SERVICE] = {
        **built,
        "cap_add": ["KILL", "SETGID", "SETUID"],  # to start and stop pi as a user who cannot read its secrets
        "mem_limit": stack.sandbox_memory_limit,
        "cpus": stack.sandbox_cpus,
        "pids_limit": stack.sandbox_pids_limit,
        # Compose fills in each $NAME of its file, and the prompts have such placeholders of their own.
        "command": [
            "python",
            "-m",
            "pull_request_review_agent",
            settings.model_dump_json().replace("$", "$$"),
        ],
        "secrets": [
            {"source": secret, "target": str(path)}
            for secret, path in zip(secrets, (credential, token), strict=True)
        ],
        "networks": [network],
        "depends_on": {
            FORGE: {"condition": "service_healthy"},
            INFERENCE_GATEWAY_SERVICE: {"condition": "service_started"},
        },
        "init": True,
        "restart": "unless-stopped",
    }
    services[EPISODE_SERVICE]["depends_on"][REVIEW_AGENT_SERVICE] = {"condition": "service_started"}
