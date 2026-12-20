- **Components** — Controlplane, IAM, Modelstore, Evalkit
- **Collaboration** — Platform and Evaluation

A researcher saw an approved request in the inbox after its temporary grant expired. Give the caller
a read-only way to tell which steps of a proposed model study they can perform now.

## Deliverables

- Build a client that evaluates a study plan against the caller's current IAM access and the
  services' published operation requirements. Separate model listing, shard download, evaluation
  submission and publication.
- Explain missing or unknown prerequisites per step, include the observation time and distinguish
  the historical request decision from effective access. Keep decisions with IAM.

## Handoff

Evaluation supplies two plans with different operations. Platform checks the output against
permitted read-only calls and a reproducible history of temporary access. The client never requests
access or initiates the study.

## Acceptance criteria

With an approved but expired request and no other grant, the affected step is unavailable. An
independent current grant restores it. Metadata access alone cannot satisfy download. Unavailable
current access yields unknown. No credential or private inbox text appears in the output.
