- **Components** — Serving, Jobsvc
- **Collaboration** — Performance and Reliability

Develop and evaluate an alternative batching policy in the in-process Serving engine. Compare it
with the existing policy under reproducible mixtures of short and long requests. Preserve request
results and resource limits, and keep the existing policy available. Leave the live serving
process unchanged.

## Deliverables

- A selectable alternative batching policy with an unchanged baseline.
- Reproducible workloads covering steady arrivals, bursts, long-request pressure and a homogeneous
  control.
- A measured recommendation identifying where the alternative is beneficial, harmful or
  inconclusive.

## Handoff

The workload definitions and correctness checks establish comparable inputs. Policy measurements
depend on both implementations producing equivalent results, and the recommendation depends on
comparable measurements across all workload classes.

## Acceptance criteria

Bounded Jobsvc benchmarks exercise merged code for both policies with identical input streams and
documented seeds. Every accepted request completes exactly once with equivalent output, and no
configured capacity is exceeded. Results include throughput, short- and long-request tail delays,
maximum wait and rejected work. A declared decision rule requires at least a 10% reduction in
short-request tail delay on mixed workloads with no more than 5% throughput loss and no material
long-request regression. Failure to meet the rule supports retaining the baseline. Simulated work
units remain separate from billed CPU-hours.
