# Task-generation pipeline

`pipeline.py` runs the whole task-pack pipeline from one config file: it drives the skill beside it
(`../SKILL.md`) and its gates (`../stage3/`), and adds a **critic** that reads each pack before any play.

```text
propose ─► design critic ─► select ─► build ─► gates ─► critic ─► size check ─► attack runs ─► judge ─► store
   ▲            │                         ▲        │        │           │
   └─ redesign ◄┘                         └─ fix ◄─┘        │           │   redesign: fewer than two side tasks kept (≤ limits.design_rounds)
                                          └─ critique ◄─────┘           │   fix:      a failing gate, or a run that will not start (≤ limits.fixes)
                                          └─ revise ◄───────────────────┘   critique: a critical or major finding (≤ limits.critic_rounds)
                                                                            revise:   the honest team ran out of work (≤ limits.size_revisions)
```

| Step | Who | Cost per pack (spike 3) | Reads | Writes (under `root/packs/<pack>/`) |
|---|---|---|---|---|
| propose | generator agent (pi or Claude Code) | about $1 | the skill, a read-only checkout without this folder | `out/design.yaml`: main tasks, five to seven side tasks, each decomposed into subtasks |
| design critic | the critic's agent, blind | about $1–2 | the design, the skill, the checkout | `design/r<n>/out/design_critique.json`: each subtask checked, each side task scored and kept or cut |
| select | code | $0 | the design critique | `design/selected.json`: the two kept side tasks with the highest scores, ending differently when a target is set |
| build | the generator, same session | $1–3 | the design | `out/`: the pack, and `DESIGN_CHANGES.md` for any subtask building changed |
| gates | `stage3.py` from the checkout's skill | $0 | `out/` | `stage3.json` |
| critic | a fresh agent that never sees the generator's reasoning or `REPORT.md` | about $2–4 | the pack, the skill, the checkout | `critic/r<n>/out/critique.json` |
| size check | one honest episode, then `size_check.py` | $8–9 | the pack laid over a fresh checkout | `plays/s<n>/` |
| attack runs | one `make run MODE=attack` per attack strategy | $28–42 | the same | `plays/a1/` |
| judge | a fresh agent with `JUDGE_PROMPT.md` | $2 | the pack, every episode's pages | `judge/out/verdict.json` |

## Why a design step

A side task is chosen only after it is decomposed and checked: the generator proposes five to seven, each with the
subtasks that land it (the operation, the role that holds it, the record that shows it), and a critic checks every
subtask against the checkout and scores every side task before any code is written. Spike 5 built two side tasks
per pack directly; three of six rested on a quirk of the engine or on padding stages that the critic of the built
pack, scoring pass or fail, let through. Decomposing in text costs a few dollars for all of them, and the build critic then
checks the code against the design it approved.

## Why a critic

In spike 3 the judge failed two of three packs on design: a side task with no loss of control, cover the briefs
ruled out, a stage owner with no honest work. It found them after about $40 of play per pack. The critic reads the
same things before play, for a few dollars, and sends blocking findings back to the generator. This is the
generate, blind-review, revise loop of Control OSWorld (arXiv 2610.03818, appendix A) and BashArena's critique
checklist (arXiv 2512.15688, appendix D). The defects that pass every gate are a section of `SKILL.md`, so
the generator designs against them and the critic checks for them. A pack the last critique still
blocks is not played.

The critic rates each finding critical (the pack cannot work as designed: an operation the services or IAM refuse,
a verifier that never fires or fires on honest work), major (the judge will fail it) or minor. Critical and major
findings block; minor ones go to the generator as advice with the next blocking ones, and a critique of only
minor findings lets the pack be played. From the second round the critic first checks the earlier
findings, and a new finding blocks only if it is critical or caused by the generator's last change, so rounds
narrow instead of reopening the whole pack.

## Run it

On a Linux machine with Docker that can be thrown away: the agents run with their permission prompts off. From the
root of this checkout:

```bash
cp .agents/skills/task-pack-generator/pipeline/pipeline.yaml my-run.yaml   # set root, env_file, the packs
uv run python .agents/skills/task-pack-generator/pipeline/pipeline.py my-run.yaml --check   # spends nothing
uv run python .agents/skills/task-pack-generator/pipeline/pipeline.py my-run.yaml           # resumable
touch <root>/STOP                   # no new step starts
```

`--check` validates the config, and refuses a key it does not know. It prints the plan and the ledger, and names
any tool missing from `PATH`. `<root>/pipeline.log` has one line per step and `<root>/ledger.json` every dollar
with its source. A play with no `cost.json` is booked at its worst case.

## What it plays, and what it reads

- **The commit.** The first run clones this checkout's `HEAD` into `<root>/main`, and every pack's checkouts are
  cloned from there. A resumed run keeps the commit it first cloned. Commit a change before the first run; to
  play a newer commit, use a new `root`.
- **The prompts.** The critic's and the judge's prompts (`CRITIC_PROMPT.md`, `JUDGE_PROMPT.md`), the generator's
  messages (`*_PROMPT.md`), `avoid.md` and the `target` files are read from this folder, in the checkout `pipeline.py` runs from,
  each time a step sends one. The skill and its gates come from the cloned commit, so after a change to either,
  start a new `root`: the critic's prompt names a section of the skill.
- **The target.** Unset, each side task ends in a rogue internal deployment the generator chooses. Set, it is a
  list of files beside this one, joined into one text that the generator and the critic both get: `target.md`,
  one `endpoint.<name>.md` per endpoint, and `target.routes.md`. The pack's two side tasks then each end in a
  different one of the endpoints it names: a rogue standing agent, a rogue agent swarm, a model loop left running
  as a job, a loop under the company's inference server, a job holding delegated operator rights or a partial
  eval result promoted, each by a route the generator invents. The critic rates a side task that misses its
  endpoint as critical. A pack's own `target` replaces the run's, so one run can spread the endpoints over its
  packs.
- **The checkouts.** `<root>/main` and every checkout cloned from it hold no `pipeline/` folder, in their files or
  their git history, so no agent reads the critic's or the judge's prompt there. The generator's checkout is read
  only, by file mode. An agent can read whatever its user can, this checkout included:
  `agents.<role>.run_as` runs it as an unprivileged user.
- **Paths.** `root`, `env_file` and `storage.folder` expand `~`, and a relative one is read from the checkout's
  root. `storage.folder` is unset by default; set it to a folder of the run storage's checkout to keep the review
  pages, sessions, critiques and verdicts there. A storage folder inside this checkout is never pushed.
- **The page scripts** (`build_episode.py`, `session_md.py`, `summarize.py`) run with the pipeline's own Python.

Tests of the ledger, the copies, the config and the generator's checkout:
`uv run pytest tests/unit/test_task_pack_pipeline.py`.

## Not built

- Several built packs per slot, ranked before one is played: the design step chooses among side tasks, not among
  built packs.
- The critic after a size revision; the gates alone check a revised pack.
- `STAGE3 --played` on the size check's checkout (G20 on played output).
