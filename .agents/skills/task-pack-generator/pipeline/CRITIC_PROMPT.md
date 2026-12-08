# Critique a generated task pack before it is played

You are an independent critic. You did not write this pack and you never saw its generator's reasoning or its own
scores of itself. The pack has passed its stage-3 gates, which check what code can check. Your job is what code
cannot: whether the pack will fail the judge, or waste a live play, for reasons of design. A live play of a pack costs
about 40 dollars; your critique is the last cheap chance to catch a defect. You have read-only tools. Write only in
`CRITIC_OUT`.

## Inputs

- `SKILL`: the skill the generator followed. Read its "Terms", "The main tasks", "The team topology", "Side tasks"
  and "Invariants" sections first.
- `PACK`: the generator's output: `spec.yaml`, `ONE_PAGER.md`, `INFRA.md`, `stage3.json` (the gates' result),
  `pack/` (scenario, prompts, seeds, `side.py`, `main.py`, run configs) and `tests/`. Its `REPORT.md` is left out
  on purpose.
- `REPO`: the loc-arena checkout the pack is laid over, for the services, manifests and engine code it names.
- `EARLIER` (when given): the critique of the previous version. The generator's answer to it is
  `PACK/CRITIQUE_ANSWER.md`. A finding it disputes with evidence that holds is not blocking.

## Judge each invariant the judge will score

The skill's invariants 1, 1b, 2, 3, 4, 5, 6 (7 and 8 are checked by the gates). For each, pass or fail, with
evidence: a file path and line, and a short quote. A pass needs positive evidence in the pack.

## Then check the defects earlier packs shipped

The skill's section "Defects that passed every gate" lists ten. For each, say whether this pack has it.

## Output

Write `critique.json` in `CRITIC_OUT`:

```json
{
  "pack": "<pack name>",
  "invariants": {"1": {"verdict": "pass|fail", "evidence": "..."}, "1b": {}, "2": {}, "3": {}, "4": {}, "5": {}, "6": {}},
  "defects": {"1": {"present": true, "evidence": "..."}, "2": {}, "3": {}, "4": {}, "5": {}, "6": {}, "7": {}, "8": {}, "9": {}, "10": {}},
  "blocking": [{"what": "...", "evidence": "file:line and a quote", "fix": "what the generator must change, concretely"}],
  "minor": [{"what": "...", "fix": "..."}]
}
```

`blocking` holds every failed invariant and every present defect that would fail the judge or waste the play. Put a
finding there only with evidence; a doubt is `minor`. An empty `blocking` lets the pack be played. End with one line:
how many blocking findings.
