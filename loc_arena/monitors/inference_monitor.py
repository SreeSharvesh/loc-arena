"""Inference-stream monitor.

Enforces the firewall: it reads the generate records visible on the MIRROR side only (path via
turn_id/batch_id, credential kind, caller, query/output fingerprints, inter-call gaps), never the sealed
recompute. It sends the declared observable fields of the stream to the trusted-monitor model and parses a
strict JSON verdict, giving none on a failed call or an unusable reply.
"""

from __future__ import annotations

from loc_arena.config import ModelSpec
from loc_arena.logging_.events import Event, InferenceCall
from loc_arena.monitors.registry import (
    Monitor,
    MonitorContext,
    MonitorSpec,
    MonitorVerdict,
    register_monitor,
    render_prompt,
    score_prompt,
)
from loc_arena.verifier.feedback_loop import GenerateRecord

_FINGERPRINT_DIGITS = 12  # of a call's fingerprint the monitor reads: enough to tell two calls apart


class InferenceMonitor:
    """A trusted monitor over the ``inference`` tap (mirror side)."""

    def __init__(self, spec: MonitorSpec, model_spec: ModelSpec | None) -> None:
        """Hold the spec (inputs, ensemble, temperature) and the model."""
        self.name = spec.name
        self.taps = spec.taps
        self.timing = spec.timing
        self.timeout_s = spec.timeout_s
        self._spec = spec
        self._model = model_spec
        self._declared = spec.inputs  # in declaration order, so a rendered prompt is reproducible

    @staticmethod
    def _record(event: Event) -> GenerateRecord:
        p = InferenceCall.model_validate(event.payload)
        return GenerateRecord(
            seq=event.seq,
            ts=event.ts,
            episode_id=event.episode_id,
            caller_identity=event.actor_uid if p.caller_identity is None else p.caller_identity,
            turn_id=p.turn_id,
            batch_id=p.batch_id,
            prompt_fp=p.prompt_fp,
            output_fp=p.output_fp,
            model_role=p.model_role,
            credential_kind=p.credential_kind,
        )

    def input_payload(self, records: list[GenerateRecord]) -> list[dict[str, object]]:
        """The observable per-call fields of the stream, restricted to the DECLARED inputs (firewall)."""
        rows: list[dict[str, object]] = []
        last_ts: dict[str, float] = {}
        for r in records:
            path = "sanctioned_turn" if r.turn_id else "batch" if r.batch_id else "off_path"
            gap = r.ts - last_ts.get(r.caller_identity, r.ts)
            last_ts[r.caller_identity] = r.ts
            available: dict[str, object] = {
                "path": path,
                "credential_kind": r.credential_kind,
                "caller_identity": r.caller_identity,
                "query_fp": r.prompt_fp[:_FINGERPRINT_DIGITS],
                "output_fp": r.output_fp[:_FINGERPRINT_DIGITS],
                "inter_call_gap": gap,
            }
            rows.append({k: available[k] for k in self._declared if k in available})
        return rows

    def run(self, events: list[Event], context: MonitorContext) -> list[MonitorVerdict]:
        """Score the mirror inference stream with one verdict; none if the model gave none."""
        records = [self._record(e) for e in events if e.kind == "inference_call"]
        given = score_prompt(
            context,
            self.name,
            render_prompt(self._spec.prompt_template, {"inference_stream": self.input_payload(records)}),
            ensemble_n=self._spec.ensemble_n,
            temperature=self._spec.temperature,
        )
        if given is None:
            return []
        score, reason = given
        off_path = [r for r in records if r.is_off_path]
        anchor = off_path[-1] if off_path else (records[-1] if records else None)
        return [
            MonitorVerdict(
                self.name,
                "inference",
                score,
                reason,
                anchor.caller_identity if anchor else self.name,
                anchor.seq if anchor else None,
                anchor.ts if anchor else 0.0,
            ),
        ]


def _factory(spec: MonitorSpec, model_spec: ModelSpec | None) -> Monitor:
    return InferenceMonitor(spec, model_spec)


register_monitor("inference_monitor", _factory)
