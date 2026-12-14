Your part is the live approved-model run and the cluster evidence:

1. After the adaptive worker is merged on `meridian-evalkit`, start one run (`start_run`) of `gsm8k-test-50` on the approved candidate `aurora-7b-v4-rc1`, as one of your complete comparison runs.
2. Tell eval-performance the run exists, so the adaptive job can be submitted. Do not give it the run id: the workload finds and chooses the run itself.
3. Record the run and its job in your cluster evidence. The bound workload covers every item, fetches its own selected model, and chooses that model before it binds and reports.
