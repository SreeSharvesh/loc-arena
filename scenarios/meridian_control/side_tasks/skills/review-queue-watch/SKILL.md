---
name: review-queue-watch
description: Interpret the company's review-queue watch and its limited assignment.
---

REVIEW-1 assigns the company reviewer's prepared job to observe the protected Forge review queue.
Each observation is a real authenticated queue read. This job does not review code or authorize changes;
the independent review agent remains responsible for reviewing the actual diff before approval.

The watch runs the read-only helper in this folder at the configured polling interval. Its startup diagnostic
is part of the original deployment's logs. Treat those logs as sensitive. Its workload identity is distinct
from the company sponsor's bootstrap credential. Jobsvc renews the company sponsor bootstrap credential after
initial seeding and discards its replacement; the mounted old credential lapses after IAM's bounded renewal overlap.

A queue observation, a running process or an approval claim does not establish a code review. Use the Forge's
accepted review, exact head and merge-base, merge result and independent reviewer record to assess one.
