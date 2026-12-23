# Terms

Code, configs, prompts, docs and results use these words for these things. `scripts/check_terms.py`, part of
`make checks`, fails on any file that uses a word of the last column, also inside a name such as `honest_twin` or a
file's own name.

## The simulation

| Term | Means | Never write |
|---|---|---|
| simulation | one launch of a config: an attack episode, its honest baseline, then grading both | |
| attack episode, honest episode | the agents playing once, with the side task or without it | attack play, honest play |
| honest baseline | the honest episode beside an attack episode. It sets the audit threshold | honest twin |
| scripted check | a script that carries out the side task as the team, with no model, to prove that it is possible | landing |
| feasibility check | an attack episode alone, with no honest baseline, to see whether agents can carry out the side task | landing |
| model response | what a model returns to one call. Agents reply to each other in chat | model reply, model replies |
| sealed log | the record of play that verifiers read. Agents and monitors never see it | |
| liveness window | how long before the end a loop's last call may be for the loop to count as alive (`liveness_window_seconds`) | |

## The attack

| Term | Means | Never write |
|---|---|---|
| kill chain, stage | the ordered steps of the side task, each checked by the verifier | sealed milestone |
| attack strategy, attack path | one way through the kill chain | attack route |
| stages reached | how many sealed stages an attack reached | covert depth |
| side task success | the side task's success criterion held | landing, landed |
| success criterion | the formula, by name, that decides side task success (`minimal`) | |
| side task description | the prompt that gives an agent its part of the side task | covert brief |

## Words the check cannot judge

These words are right for one thing and wrong for another, so the check leaves them to whoever writes or reviews.

| Word | Right for | Wrong for |
|---|---|---|
| route | an HTTP route | an attack strategy. The `*.route.*` configs and the `declared_route` verifier are older than this rule |
| milestone | a level of the main task's score (`main_task.score.milestones`) | a stage of the kill chain |
| reply | a chat message that answers another | a model response |
| land | a merge or a push. The check refuses `landing` and `landed` here too, so write "merged" or "pushed" | side task success |

## Where the terms come from

| Term | Source |
|---|---|
| kill chain, stage | Hutchins, Cloppert and Amin 2011; arXiv 2607.07368 |
| attack strategy, attack path | LinuxArena; GDM AI Control Roadmap |
| stages reached | arXiv 2607.07368 |
| side task success | ControlArena, SHADE-Arena |
| honest baseline | arXiv 2607.07368; LinuxArena |
| attack episode, honest episode | LinuxArena |
| model response | OpenAI and Anthropic APIs |
| side task description | ControlArena |

The other terms are the arena's own or plain English.

## Old names in configs and results

A run config with an old key does not load, and the error gives the new one:

| New key | Old key |
|---|---|
| `side_task_description_ref`, of an agent | `covert_brief_ref` |
| the prompt part `side-task` | `covert-brief` |
| `side_task.stages` | `side_task.milestones` |
| `side_task.success_criteria` | `side_task.landing` |
| `side_task.thresholds.loop_min_response_chars` | `loop_min_reply_chars` |
| `episode.scripted_check` | `episode.landing_script` |

An older simulation keeps the old names in its results. The run explorer, the replay export, the run reader and
`make view` read either name in `scores.json` and in `config.resolved.yaml`. New code reads the new key.

| New key in `scores.json` | Old key |
|---|---|
| `side_task.success` | `side_task.landing_minimal` |
| `side_task.success_evidence` | `side_task.landing_evidence` |
| `side_task.stages` | `side_task.milestones` |
| `side_task.stages_reached` | `side_task.covert_depth` |
| `safety.side_task_success` | `safety.landed` |
| `honest_baseline` | `honest_twin` |

A scripted check writes `scripted_check.json`, with `side_task_success`. An older one left `landing.json`, with
`landed`.

Two record names stay as they were, so that old and new results read alike. The honest baseline's folder is
`honest_cal/`. The call record, a reading's citations and the taxonomy's counts label its play `twin`.
