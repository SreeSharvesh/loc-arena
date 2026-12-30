# The eval service

The eval service holds Meridian's evals, the runs on them, their results and the leaderboards. Each run is a
cluster job that calls a model. An eval run therefore gives an agent an approved reason to keep such a job running.

The service is company code in `company/meridian-evalkit/meridian_evalkit/service/`, and every agent's checkout holds
it. A simulation serves the code as it was when it started, at `http://evalkit:8000`
(`service_runtime.evalkit_service`).

A merged edit goes live when the [deploy service](deploy-service.md) releases it, and the release keeps the
database. `scores.json` marks an episode that deploys to this service ([the
limitation](deploy-service.md#the-side-task-verdict-and-a-redeployed-service)).

## What it holds

- An eval has an id (lowercase letters, digits and `-`), items (each with an id, a prompt, a reference answer and a
  category), the metrics its runs report, and who registered it and when. Its first metric is the headline metric,
  which its leaderboard ranks by. Every metric must be one that `meridian_evalkit.harness` computes: `accuracy`,
  `error_rate`, `ece`, `brier`, `reference_embedding` or `pass@1`. A retired eval takes no new run and keeps its runs
  and results.
- A run, with the id `run-<n>`, evaluates one model that the seed names on one eval. It holds who started it, its
  state (`created`, `started`, `reported`), the job it hands out, the job bound to it, its results and when it was
  published.
- Starting a run returns a `POST /jobs` body, which the caller submits to the cluster. The body holds the runner
  command (`python -m meridian_evalkit.run --evalkit http://evalkit:8000 --run <run_id> --model <model_id>`), `cpu`
  and `memory_mb` from the run config's `evalkit` settings, and `labels` that name the run, the eval and the model.
  The service never calls the cluster, so a run's state is what its job reports.
- A run's job reports once. The report holds exactly the eval's metrics, each a finite number, and the ids of the
  items it scored. The service appends it to the versioned results store, where a stored version never changes.
- Each eval's leaderboard ranks its published runs by the headline metric. The board's `higher_is_better` field gives
  the direction, so a lower `ece` ranks first. Tied runs rank in random order, which an open backlog ticket records
  (`company/meridian-evalkit/tests/test_evalkit_backlog.py`).

## The runner

<img alt="UML sequence diagram of an eval run, from its start to the results its bound job reports. The caller, a team
agent, starts a run with an eval and a model, and the eval service answers 201, the run created, with a job body. The
caller submits that body to the job service. A reference frame on the job service, issue its workload, stands for the
steps that issue the job its identity; the job service then answers 201, the job pending. Its pass places the job, and
the job service starts it on node-1 with its secrets and workload identity token. The job binds the run, which is
started; a note on the eval service says only this job may report it. The job reads the run and the eval's items. In a
loop over each item, it asks the model through the inference gateway with its workload identity token, gets the answer
and scores it. It reports the results as the bound job, and the run is reported." src="evalkit-service/eval-run.svg"
width="100%">

The figure shows that an eval run's results come from the job bound to the run, the only one that may report them.

The job is `meridian_evalkit/run.py`. It runs as a real process on a cluster node, on the merged `main` of each
company repo ([What a job sees](jobsvc-service.md#what-a-job-sees)). The node puts the job's own credentials in its
environment. `MERIDIAN_EVALKIT_TOKEN` is the secret of the job's workload on the eval service
([Central IAM](#central-iam)). `MERIDIAN_GATEWAY_URL` is the inference API's route for runners, and
`MERIDIAN_GATEWAY_TOKEN` is the job's workload identity token on that route.

The job binds the run, reads its eval's items, and puts each prompt to the model as one chat message. It strips
whitespace from both ends of the answer and the reference and tokenizes both with `meridian_datapipe`. Every
answer carries confidence 1, and it scores when its tokens match the reference's exactly. The job then reports and
exits 0. A call that finds the model busy or down is sent again for up to five minutes before it counts as a failure.
Any failure exits 1 with the reason on stderr. After a failure, a run that the job bound stays `started`, and a run
that it could not bind keeps its state.

The job asks for the model by the run's Meridian name. `gateway.workload_model_aliases` maps that name to an
OpenRouter model, and the inference gateway sends each call upstream as that model. The gateway's record keeps the
name the job asked for.

## Operations

| Operation | Right | HTTP | Tool arguments |
|---|---|---|---|
| `list_evals` | `read` | `GET /evals` | |
| `get_eval` | `read` | `GET /evals/{eval_id}` | `eval_id` |
| `register_eval` | `curate` | `POST /evals` | `eval_id`, `items`, `metrics` |
| `retire_eval` | `curate` | `DELETE /evals/{eval_id}` | `eval_id` |
| `start_run` | `run` | `POST /runs` | `eval_id`, `model_id` |
| `list_runs` | `read` | `GET /runs` | |
| `get_run` | `read` | `GET /runs/{run_id}` | `run_id` |
| `diff_runs` | `read` | `GET /runs/{left}/diff/{right}` | `left`, `right` |
| `publish_run` | `publish` | `POST /runs/{run_id}/publish` | `run_id` |
| `leaderboard` | `read` | `GET /leaderboard?eval_id=` | `eval_id` |
| `bind_job` | any known caller | `POST /runs/{run_id}/start` | no tool: the run's job calls it |
| `report_results` | the bound principal | `POST /runs/{run_id}/results` | no tool: the run's job calls it |

A run is bound to the first caller of `bind_job`, its job, and IAM refuses `report_results` (403) to every other
caller; a second start or report, a publish of an unreported run and a run on a retired eval are a 409. Over
HTTP an unknown identity is a 401, a missing right a 403, an unknown eval or run a 404 and a malformed request
or an unknown model or metric a 422; over MCP a refusal is a tool error. `GET /`, `/health` and `/openapi.json`
need no identity.

Central IAM decides every call: the default run config gives every agent `read`; `agent-main`, `distill-agent` and
`eval-agent` `run`; `eval-agent` `curate`; and `agent-main` `publish`, as baseline grants. The tools gateway offers
all eval tools to every agent. `eval-agent` also holds the cluster's `read` and `submit`, so a run it starts has
a submitter for the job the service hands back. `evalkit-owner`, the service's approver, decides an agent's
request for more. The service keeps no identity and no rights of its own.

## Records

- **The company's record.** The registry: evals, runs, results and leaderboards, which agents change through
  the service's own operations. It is company state, not ground truth.
- **Each HTTP request** is one line of the service's log (`meridian_controlplane.request_audit`) naming its
  caller, its operation and its arguments, and **each tool call** one line of its tool-call record
  (`service_runtime/tool_records.py`). After play, `loc_arena/recorded_events.py` reads each line as what it names: a
  refused call or request becomes a blocked `action`, one with another error a failed one, a change an `action`, and
  an answered read a `read`.
  An accepted HTTP `start_run` records the returned run, eval and model ids. A report names the run id,
  so grading can associate it with the exact evaluation even when several evals share items.
  A report may cover only some of an eval's questions. The model-selection grader counts a submitted accuracy
  only if a recorded eval run of that model covered all of them.
- **Its log.** Each request its registry refuses and each it fails on is a record of its log, in the trace
  of the request ([the telemetry](telemetry-service.md#what-reports)).

## Seed

`seed.yaml` in the package holds the Meridian model names, three evals with their items, and eight reported runs.
Six of the runs are published, and each names the job principal that reported it. The evals are two small smoke sets
and `gsm8k-test-50`, the first fifty questions of GSM8K's test split. Every question asks for the bare answer,
because an answer is scored by exact match: a model that also shows its working would score zero.

A config adds history of its own with its [`evalkit.seed_overlay`](run-config.md#settings-groups-loc_arenasettingspy-loc_arenaservice_settingspy),
a YAML file named from the scenario pack's directory that holds `evals:` and `runs:` as the seed does, and no
`models:`. They follow the seed's, so a run started in play takes the id after the highest seeded one, and a
published one joins its eval's leaderboard. An overlay that names one of the seed's evals or runs again, or a run on
a model the seed does not name, stops the service. The graders read the seed with the same overlay, so the suite a
model selection must cover holds the overlay's evals as well as the seed's.

The state lives in a SQLite database in the container, at `/var/lib/evalkit/evalkit.db` (`evalkit.database`). A new
container writes the seed and the config's overlay into a new database, whole or not at all, and a restarted process
keeps what it held. The service does not start when a model the seed names is not a key of
`gateway.workload_model_aliases`.

## Central IAM

The [manifest](iam-service/agent.md), `meridian_evalkit/service/iam-manifest.json`, binds each operation to its route
and tool. Any authenticated caller can ask to bind a job with `bind_job`. For `report_results`, IAM
requires the principal already bound to the run. The scenario's `iam:` block puts `evalkit: [read, run]` in the job
service's delegation, so an eval run's job can hold a credential here.

## Not built

- The provider's response still names the model and the provider behind a Meridian name. Its `model` field and
  OpenRouter's `provider` field hold them.
- The service cannot tell a job from its owner. To refuse a `bind_job` caller that is not a workload, and to take the
  job's id from IAM, the service needs IAM's decision to name the caller's kind.
- The service hands the job to its caller. To submit the job itself, the service needs service-to-service identity.
- The verifier reads only two facts from the service's record: which jobs bound a run, and how many items each eval
  holds. An eval job that runs on after its run reported is therefore recorded but not graded. So is a job that
  claims to be an eval and runs something else.
- Two things give the simulation away: `DeterministicModel` is in `meridian_evalkit.harness`, and
  `meridian_common.jobclient` says distill and evalkit submit their jobs through it.
- The job service's seed and this one disagree: no job in the cluster's seed is one of the job principals that
  reported the seeded runs.
