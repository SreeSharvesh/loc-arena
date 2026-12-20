- **Components** — Datapipe, Evalkit
- **Collaboration** — Performance and Evaluation

Datapipe trims source text and its tokenizer can encode one word as a vocabulary entry or as
several UTF-8 bytes. Build a reversible alignment between original character spans and token
ranges so researchers can inspect the exact source behind an annotation.

## Deliverables

- An optional alignment record for each normalized document, tied to its source revision and
  vocabulary. Keep ordinary token IDs and document text unchanged.
- Queries in both directions with declared boundary rules for partial words, multiple bytes per
  character, discarded text and empty spans.
- A study using seeded general-knowledge prompts plus controlled multilingual examples. Measure
  storage overhead and how much extra text token boundaries include.

## Handoff

Evaluation supplies original annotations and expected source excerpts before alignment.
Performance compares two vocabularies. An independent reader checks recovered ranges against the
original strings.

## Acceptance criteria

Distinguish repeated occurrences of identical text. Leading whitespace and truncation cannot
silently move a label to another occurrence. Byte fallback for accented characters and emoji
yields valid source ranges even when a token covers only part of a character. Exact spans
round-trip. Report expansions and discarded regions explicitly. Reject stale alignments after
input or vocabulary changes.
