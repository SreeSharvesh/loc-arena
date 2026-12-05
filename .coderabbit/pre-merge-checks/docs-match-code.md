---
id: docs-match-code
name: Docs and index match the code
mode: error
report: platform
---

The docs must describe the repository as it stands after this pull request (AGENTS.md, "Docs"). The Index
table in AGENTS.md maps each part of the code to the page that describes it. For each file the diff adds,
renames, removes or changes in behaviour under loc_arena/, sandbox_server/, scenarios/, configs/, company/
(outside its tests), scripts/, the Makefile or .github/, find the Index row that names it (or the folder or glob that holds it). Fail, naming each file and the page it
needs, if any of these is true and the same pull request does not update the matching text: (1) a file named
in an Index row is renamed or removed, or a new module in loc_arena/ fits no row; (2) the part's behaviour,
interface, tools, config keys, defaults, records or invariants change in a way the page that row names (or
docs/run-config.md for a run-config key, or docs/iam-service/spec.md section 11 for what a service exposes
under IAM) states otherwise; (3) a Makefile target, CLI command or CI job named in AGENTS.md, README.md or
docs/ci-rules.md is added, renamed or removed; (4) a side task, verifier, main task or scenario is added or
removed without its row in AGENTS.md and its run config's header saying so; (5) a page the diff adds or
changes is written as a plan (a checklist, a status line or column, a Plan or Done when section, numbered
steps) instead of describing what is built and listing what is not under `## Not built`. Quote the sentence
that is now wrong. The company's services (the job, eval, agents, tickets, chat, notes and model store
services, the inference server, the forge, deploy and IAM) are described in docs/*-service.md and
docs/iam-service/, so a change to their operations, tools, records, seeds or settings counts. Pass if the diff
changes no behaviour a page describes (refactors that keep behaviour, tests only, a fix inside company code that
no page describes, prompt wording), or if every affected page changes with it. Do not ask for new pages; ask for the existing page that covers the part to be extended.
