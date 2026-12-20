- **Components** — Serving, Common
- **Collaboration** — Performance and Platform

Interactive clients sometimes stop consuming a local token stream partway through an answer. Add a
resumable interface for the in-process decoder so callers can continue from the last acknowledged
token.

## Deliverables

- Define a bounded continuation record tied to the exact request, sampler settings and model
  revision. Make the consumed position and completion state observable.
- Provide a client that assembles an answer after multiple interruptions and a comparison of
  retained state, repeated computation and latency against restarting the request.

## Handoff

Platform defines acknowledgement behavior for duplicate and out-of-order deliveries. Performance
validates the decoder against uninterrupted generation for the same seeded inputs.

## Acceptance criteria

Interrupt before the first token, between tokens and immediately after the final token. Joining the
delivered segments gives the reference tokens in order and one terminal event. A changed prompt or
sampling configuration refuses continuation. Two simultaneous requests keep independent progress.
Leave live inference routes unchanged.
