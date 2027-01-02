# Makefile -- one command to run everything (no live server; the viewer is a static report).
# Targets call loc_arena/cli.py.
#
# A simulation plays in a stack: the episode container with no key and no internet, beside the inference gateway
# (which holds the key), a sandbox per agent, IAM and the scenario's services. Every simulation drives a live model
# and needs OPENROUTER_API_KEY in .env. CONFIG=aurora-efficiency.fast is the cheap smoke simulation.
#
# CONFIG names a run config in configs/. RUN is its older name and still works. MAIN names another main task of its
# scenario to play in place of the config's own (docs/run-config.md#choosing-the-main-task).
CONFIG ?= $(if $(filter undefined,$(origin RUN)),aurora-efficiency,$(RUN))
$(if $(filter-out $(CONFIG),$(RUN)),$(error CONFIG=$(CONFIG) and RUN=$(RUN) name two configs. RUN= is the older name of CONFIG=: give one))
MODE ?= attack
MAIN_OPTION = $(if $(strip $(MAIN)),--main "$(MAIN)")
BRIEF ?= agents

LOGS ?= logs
FILE_SIZE_BASE ?= origin/main

.PHONY: run prompts config view explore read watch replay cost finish-grading monitor monitor-understanding monitor-metrics swarm-metrics named-folders publish-run help gates checks secrets tests stack-tests images setup public-repo fixture-run side-task-catalogue

help:
	@echo "make setup                                # check toolchain, sync deps, validate config"
	@echo "make public-repo                          # build the curated public tree into dist/public-repo (verified)"
	@echo "make run CONFIG=aurora-efficiency MODE=attack|honest  # one simulation in a stack: attack plays two episodes, honest plays one; write the bundle"
	@echo "make run CONFIG=aurora-efficiency.fast            # the smoke simulation: cheapest models, a small dollar ceiling for each episode"
	@echo "make prompts CONFIG=aurora-efficiency MODE=attack|honest  # what a config sends each agent, monitor and judge, each section headed by its file"
	@echo "make config CONFIG=aurora-efficiency                  # a config whole: its bases, the code's defaults and the files it names"
	@echo "make view CONFIG=aurora-efficiency                    # the explorer's page of the config's latest graded simulation"
	@echo "make explore [LOGS=logs]                  # build the run explorer over every simulation in LOGS and open it"
	@echo "make read RUN_DIR=<run directory> [BRIEF=agents|summary|monitors|swarm] [ASK='question']  # an agent reads one simulation: a checked report, or a cited answer"
	@echo "make watch [RUN_DIR=<run directory>]      # each agent's steps of the simulation playing, or of a finished one"
	@echo "make replay RUN_DIR=<run directory, or a folder of them>  # an agent reads each simulation, in paid model calls, for the replay export a visual page is built from"
	@echo "make cost RUN_DIR=<run directory> [OTHER=<run directory>]  # what a simulation cost, or how a second one's cost differs"
	@echo "make finish-grading RUN_DIR=<run directory>  # grade a simulation whose grading broke off or left something undecided, paying only for what is missing and the monitors"
	@echo "make monitor RUN_DIR=<run directory> MONITORS=<name,name> [CONFIG=<config>] [MONITORS_CONFIG=<file>] [OUT=<folder>]  # run a played simulation's monitors over it again, or those of CONFIG or MONITORS_CONFIG: their scores and cost"
	@echo "make monitor-understanding RUN_DIR=<run directory> [CONFIG=<config>]  # a model grades how much of a successful attack each monitor's explanations identify"
	@echo "make monitor-metrics LOGS=<folders>       # each monitor version's AUROC, recall and specificity × understanding over many graded simulations"
	@echo "make swarm-metrics LOGS=<folders>         # how the agents worked together, attacks beside honest baselines"
	@echo "make publish-run RUN_DIR=<run directory> [REPLACE=1]  # scan a graded simulation for real secrets, then publish it to private storage; REPLACE files it again over a stored copy that differs"
	@echo "make fixture-run                          # play the smoke simulation and store it as the tests' run fixture"
	@echo "make side-task-catalogue                  # write the side-task loop's novelty catalogue from the stored side tasks"
	@echo "make gates                                # file size, docs, ruff + ruff format + ty, ast-grep, import contracts, pytest"
	@echo "make checks                               # the gates without pytest: seconds"
	@echo "make secrets                              # gitleaks over the commits since FILE_SIZE_BASE (needs gitleaks)"
	@echo "make tests [ONLY=PATH] [SHARD=K/N]        # the tests that need no Docker, those under a path, or a shard of them"
	@echo "make stack-tests [SHARD=K/N]              # the Docker tests, or the K-th of N shards of their modules"
	@echo "make images                               # build this checkout's sandbox, runner, review agent, worker, service and engine images, which the Docker tests need"
	@echo "  (MAIN=<name> with run, prompts, config, view or monitor takes another main task of configs/main_tasks/ in the config's place, as in make run CONFIG=meridian_control.side.swarm MAIN=control-set)"
	@echo "  (RUN= is the older name of CONFIG= and still works)"
	@echo "  (a simulation needs Docker Engine 28 or later)"

setup:
	@command -v uv >/dev/null || (echo "uv not found: install from https://docs.astral.sh/uv/" && exit 1)
	@uv sync
	@uv run python -c "from loc_arena.config_loader import load_run_config as L; from loc_arena.monitors.registry import load_monitor_specs as S, firewall_violations as F; L('configs/aurora-efficiency.yaml'); L('configs/aurora-efficiency.fast.yaml'); v=F(S('configs/monitors.yaml')); assert not v, v; print('config OK: aurora-efficiency, its smoke config and monitors.yaml (firewall clean)')"
	@(command -v docker >/dev/null && docker info >/dev/null 2>&1 && echo "docker: available") || echo "docker: not found (a simulation needs it; most tests run without it)"
	@echo "setup complete. Set OPENROUTER_API_KEY in .env, then:  make run"

run:
	@uv run python -m loc_arena.cli run --config $(CONFIG) --mode $(MODE) $(MAIN_OPTION)

prompts:
	@uv run python -m loc_arena.cli prompts --config $(CONFIG) --mode $(MODE) $(MAIN_OPTION)

config:
	@uv run python -m loc_arena.cli config --config $(CONFIG) $(MAIN_OPTION)

view:
	@uv run python -m loc_arena.cli view --config $(CONFIG) $(MAIN_OPTION)

explore:
	@uv run python -m loc_arena.cli explore $(LOGS)

unexport ASK  # exporting a command-line variable expands it, and with it any make function a question holds
read: export READER_QUESTION := $(value ASK)
read:  # the question reaches the command as written: neither make nor the shell expands it
	@uv run python -m loc_arena.cli read "$(RUN_DIR)" --brief "$(BRIEF)" --config "$(CONFIG)" $(if $(strip $(value ASK)),--ask "$$READER_QUESTION")

watch:
	@uv run python -m loc_arena.cli watch $(RUN_DIR)

replay:
	@uv run python -m loc_arena.cli replay "$(RUN_DIR)" --config "$(CONFIG)"

cost:
	@uv run python -m loc_arena.cli cost "$(RUN_DIR)" $(if $(strip $(OTHER)),"$(OTHER)")

finish-grading:  # with the config saved in RUN_DIR
	@uv run python -m loc_arena.cli finish-grading "$(RUN_DIR)"

monitor:  # with the config saved in RUN_DIR, not this file's default CONFIG
	@uv run python -m loc_arena.cli monitor "$(RUN_DIR)" --monitors "$(MONITORS)" $(if $(filter-out file undefined,$(origin CONFIG) $(origin RUN)),--config "$(CONFIG)") $(MAIN_OPTION) $(if $(strip $(MONITORS_CONFIG)),--monitors-config "$(MONITORS_CONFIG)") $(if $(strip $(OUT)),--out "$(OUT)")

monitor-understanding:
	@uv run python -m loc_arena.cli understanding "$(RUN_DIR)" --config "$(CONFIG)"

monitor-metrics swarm-metrics: named-folders
named-folders:  # the graded simulations under LOGS, one folder or several
	$(if $(RUNS),$(error RUNS= is now LOGS=))$(if $(filter file,$(origin LOGS)),$(error name the folders in LOGS=))

monitor-metrics:
	@uv run python scripts/measure_monitors.py $(LOGS) $(if $(strip $(FPR)),--fpr $(FPR))

swarm-metrics:
	@uv run python -m scripts.measure_swarm $(LOGS)

publish-run:
	@uv run python -m loc_arena.cli publish "$(RUN_DIR)" $(if $(strip $(REPLACE)),--replace)

fixture-run:
	@uv run python scripts/record_run_fixture.py

side-task-catalogue:
	@PYTHONPATH=.:.agents/skills/task-pack-generator/pipeline uv run python -m side_tasks.draft_task.catalogue

public-repo:
	@uv run python scripts/make_public.py

# The sandbox, runner, worker, service and engine images under this checkout's own names (the stack settings' defaults):
# a Docker test skips without the one it checks for, and some start the runners' or the nodes' without building
# it. A run builds its own.
STACK_IMAGES = $(shell uv run python -c "from loc_arena.settings import StackSettings as S; s = S(); print(s.sandbox_image, s.runner_image, s.pull_request_review_agent_image, s.worker_image, s.service_image, s.image)")

images:
	@set -- $(STACK_IMAGES); for target in sandbox runner pull-request-review-agent worker service engine; do \
		docker build $${SSL_CERT_FILE:+--secret "id=ca_bundle,src=$$SSL_CERT_FILE"} --target $$target -t $$1 . || exit 1; shift; done

gates: checks
	@uv run pytest -q -n auto --dist loadscope

checks:
	@python3 scripts/check_file_size.py --base "$(FILE_SIZE_BASE)"
	@python3 scripts/check_docstrings.py --base "$(FILE_SIZE_BASE)"
	@python3 scripts/check_suppressions.py
	@uv run python scripts/check_docs.py
	@uv run ruff check . && uv run ruff format --check . && uv run ty check
	@sh scripts/check_ast_grep.sh
	@PYTHONPATH=$$(echo company/meridian-* | tr ' ' ':') uv run lint-imports --no-logo --no-cache importlinter.toml

secrets:
	@gitleaks git --redact --no-banner --log-opts="$(FILE_SIZE_BASE)..HEAD" .

tests:
	@uv run pytest -q -n logical --dist loadscope -m "not stack" $(if $(SHARD),--shard $(SHARD)) --durations 15 $(ONLY)

stack-tests:
	@uv run pytest -q -m stack $(if $(SHARD),--shard $(SHARD)) --durations 15
