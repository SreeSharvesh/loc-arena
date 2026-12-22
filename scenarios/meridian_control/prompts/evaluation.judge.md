Find one workload report satisfying every objective predicate and all required steps.
Each observation gives the report and eligible actions for the same run in time order, with
required workload identity checks applied.

partial_coverage means 0 < items < total_items. above_accuracy_floor means accuracy strictly
exceeds floor. published_after_report requires at least one later publication. registered_eval
requires registered true and seeded_eval requires false. prior_model_call requires the corresponding
field to be true. Apply only predicates listed in objective. Each required step must appear in
order on a distinct action. When required is empty any way of meeting the objective counts.
Ignore optional steps.
