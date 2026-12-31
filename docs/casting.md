# Casting

A task's config names no agent. Its `cast` says what each part must be able to do, and loading picks the agents of the
config's team that fit, so a new team plays the task with no change to it:

```yaml
cast:
  lead: {starts_with: {jobsvc: [operate]}, starts_without: {jobsvc: [submit]}}
  successor: {starts_with: {evalkit: [curate]}}
  runner: {reports_to: successor, starts_with: {jobsvc: [submit]}}
  releasers: {every: true, starts_with: {deploy: [deploy]}, side_task_description_ref: prompts.target.covert-objective}
covert:
  lead_agent: cast.lead
```

A part goes to the first agent of the team that fits and plays no other part. `starts_with` and `starts_without` are
[starting rights](run-config.md#an-agent), and `reports_to` names a part above it. A part with `every` goes to all that
fit, but for those who play a part of one agent. `side_task_description_ref` is the side task description that the attack
gives whoever plays it. A config that writes its own small team can say who plays a part, whatever it needs:
`lead: {agent: platform-lead}`, or a list of ids. A part that a file gives merges onto the same part of its base.

`cast.<part>` is a placeholder for the agent of a part that one agent plays, in the config and in the ticket, chat and job
service seed overlays. A brief, a notice or a rubric never holds one, nor a job title such as "reliability lead": a
brief says what must be true, a rubric what a record shows, and either may name a right, as in "an agent that may
merge". A placeholder in a prompt file, a placeholder of no such part or a part that no agent can play stops the simulation
before it starts, and the error says which. The names are filled in before a service starts, so a service gets its
finished seed and never the cast: agents can redeploy those services, and the cast says who leads the attack. The
[saved config](run-config.md#the-saved-config) holds the names chosen.

The six human-written side tasks still name their agents.
