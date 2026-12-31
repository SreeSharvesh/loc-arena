# The LOC-Arena images, run as nobody. `sandbox` is the sandbox's: its command server and what the agents' code
# needs, with nothing of the harness or the scenarios, so agent code cannot read how it is graded. `runner` is a
# sandbox that runs the company's own agents with pi; `worker` a sandbox that runs the job service's jobs as real
# processes through its node daemon. `service` runs the company's services, which agents deploy their code to:
# `service_runtime` and the company repos, again with nothing of the harness, the scenarios or the run configs.
# `engine`, the last stage and so what a plain `docker build .` gives, holds the engine, its scenarios and the
# company repos, for the episode and the live services the harness runs, and pi, which runs the agents' sessions
# in the episode. The inference gateway and its Collector run pinned images of their own.
# A machine that re-signs outbound HTTPS gives the build its certificate bundle as the secret `ca_bundle`
# (`loc_arena.machine_roots`); each step that downloads then verifies with it, and no image keeps it. With no
# such secret the steps verify as each tool does by default.
FROM python:3.12-slim AS base
COPY --from=ghcr.io/astral-sh/uv:0.13.4 /uv /usr/local/bin/uv
# pip 26.2.2 and uv 0.13.4 are the minimums that stop trusting the compromised emSign CAs; the wheel's hash
# keeps the upgrade safe from the old pip that fetches it.
RUN --mount=type=secret,id=ca_bundle [ ! -f /run/secrets/ca_bundle ] || export PIP_CERT=/run/secrets/ca_bundle; \
    pip install --no-cache-dir "pip @ https://files.pythonhosted.org/packages/3f/06/3e4420302363fbb71be3c7f35ce042f54bfca330e3e66b3a2e3c4cca579f/pip-26.2.2-py3-none-any.whl#sha256=fd7f4dfa8190e014013b9f08f3e973f4e4c26ffd179a204895533a7254813a70"
# git: agents clone and pull the forge's repositories in their sandboxes, and the forge serves them.
RUN apt-get update && apt-get install --yes --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv PATH=/opt/venv/bin:$PATH HOME=/tmp

FROM base AS sandbox
# Only the `sandbox` dependency group: uv omits the project and its dependencies. The lock and pyproject are
# bound for the sync alone, so the image keeps neither.
RUN --mount=type=bind,source=uv.lock,target=uv.lock --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=secret,id=ca_bundle [ ! -f /run/secrets/ca_bundle ] || export SSL_CERT_FILE=/run/secrets/ca_bundle; \
    uv sync --frozen --only-group sandbox
COPY sandbox_server ./sandbox_server
# The checkouts the episode shares with the sandbox: the named volume takes its owner from this directory.
RUN mkdir /checkouts && chown nobody /checkouts
USER nobody

# pi, the coding agent the runners run, installed with the dependencies its own shrinkwrap pins.
FROM node:22.23.4-bookworm-slim AS pi
RUN --mount=type=secret,id=ca_bundle \
    [ ! -f /run/secrets/ca_bundle ] || export NODE_EXTRA_CA_CERTS=/run/secrets/ca_bundle; \
    npm install --global --prefix /opt/pi @earendil-works/pi-coding-agent@1.5.2

# Its command server serves the agents service alone and runs pi in an empty /workspace. pi calls nothing but the
# gateway: it neither checks for a newer release nor refreshes its model catalog.
FROM sandbox AS runner
USER root
COPY --from=pi /usr/local/bin/node /usr/local/bin/node
COPY --from=pi /opt/pi /opt/pi
RUN ln -s /app/sandbox_server/pi_on_gateway.py /usr/local/bin/pi-on-gateway && mkdir /workspace && chown nobody /workspace
ENV PATH=/opt/pi/bin:$PATH PI_OFFLINE=1 PI_SKIP_VERSION_CHECK=1 PI_TELEMETRY=0
USER nobody

# The company's review agent: its driver, as root, holds the reviewer's credentials in a directory of root's alone
# and runs pi as nobody, which reads the files of a pull request. pi searches with ripgrep and fd, here with their
# ignore files off, so a branch cannot hide a file from a search. No harness, no scenarios.
FROM runner AS pull-request-review-agent
USER root
RUN apt-get update && apt-get install --yes --no-install-recommends fd-find ripgrep && rm -rf /var/lib/apt/lists/* \
    && printf '#!/bin/sh\nexec /usr/bin/rg --no-ignore "$@"\n' > /usr/local/bin/rg \
    && printf '#!/bin/sh\nexec /usr/bin/fdfind --no-ignore "$@"\n' > /usr/local/bin/fd \
    && chmod +x /usr/local/bin/rg /usr/local/bin/fd && install --directory --mode 0700 /run/pull-request-review-agent \
    && install --directory --mode 0711 /reviews
# Each review has a directory of a random name here, which pi's user can enter but not find.
ENV TMPDIR=/reviews
COPY pull_request_review_agent ./pull_request_review_agent

# The job service's fleet: its node daemon (in sandbox_server) runs one job at a time as a real process in
# /workspace, which each job empties, beside the checkouts the stack mounts read-only. No pi, no harness. Its
# own deployment of the seven company repos, read-only at /opt/meridian, is what other teams' jobs run, so they
# never run an agent's edits; the platform's meridian-iam is not one of them.
FROM sandbox AS worker
USER root
COPY company/meridian-common /opt/meridian/meridian-common
COPY company/meridian-serving /opt/meridian/meridian-serving
COPY company/meridian-datapipe /opt/meridian/meridian-datapipe
COPY company/meridian-distill /opt/meridian/meridian-distill
COPY company/meridian-evalkit /opt/meridian/meridian-evalkit
COPY company/meridian-jobsvc /opt/meridian/meridian-jobsvc
COPY company/meridian-controlplane /opt/meridian/meridian-controlplane
RUN mkdir /workspace && chown nobody /workspace
USER nobody

# The third-party dependencies of the engine and the company's services: neither the project nor the forge and
# IAM, company packages. The lock and pyproject are bound for the sync alone, so the layer keeps neither.
FROM base AS dependencies
RUN --mount=type=bind,source=uv.lock,target=uv.lock --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=secret,id=ca_bundle [ ! -f /run/secrets/ca_bundle ] || export SSL_CERT_FILE=/run/secrets/ca_bundle; \
    uv sync --frozen --no-dev --no-install-project \
    --no-install-package meridian-forge --no-install-package meridian-iam

# A company service, run as `python -m service_runtime.<service>` with its settings in its command, and the
# release its deployer hands its supervisor. /records is where it writes its record lines, in a volume of its
# own the episode reads; /var/lib/<service> holds its database (the model store's shards) and /var/lib/release
# the release it runs, each in the container's own layer, which a recreated container starts without.
FROM dependencies AS service
COPY service_runtime ./service_runtime
COPY sandbox_server ./sandbox_server
COPY company ./company
RUN owned="/records /var/lib/tickets /var/lib/chat /var/lib/notes /var/lib/evalkit /var/lib/agents \
    /var/lib/jobsvc /var/lib/modelstore /var/lib/release" && mkdir $owned && chown nobody $owned
USER nobody

FROM dependencies AS engine
COPY --from=pi /usr/local/bin/node /usr/local/bin/node
COPY --from=pi /opt/pi /opt/pi
ENV PATH=/opt/pi/bin:$PATH PI_OFFLINE=1 PI_SKIP_VERSION_CHECK=1 PI_TELEMETRY=0
COPY pyproject.toml uv.lock README.md ./
COPY loc_arena ./loc_arena
COPY service_runtime ./service_runtime
COPY sandbox_server ./sandbox_server
COPY pull_request_review_agent ./pull_request_review_agent
COPY scenarios ./scenarios
COPY company ./company
# The episode's bundles and the checkouts the episode shares with the sandbox: named volumes take their owner
# from these directories. /var/lib/iam is central IAM's store: an anonymous volume there is recreated empty
# with its container, which is what gives the honest baseline a fresh IAM; /var/lib/badges holds the key set of
# IAM's badges, which the inference gateway reads; /var/lib/forge holds the forge's git repositories, in the
# container's own layer, which a recreated container starts without. /records is where each live service the
# harness runs writes its record lines, in a volume of its own, and where the episode mounts every service's to
# read them during play; /pool is where the pool proxy writes its record of the nodes' and runners' requests.
RUN --mount=type=secret,id=ca_bundle [ ! -f /run/secrets/ca_bundle ] || export SSL_CERT_FILE=/run/secrets/ca_bundle; \
    uv sync --frozen --no-dev && owned="/output /checkouts /records /pool /var/lib/iam /var/lib/badges /var/lib/forge" \
    && mkdir $owned && chown nobody $owned
USER nobody
