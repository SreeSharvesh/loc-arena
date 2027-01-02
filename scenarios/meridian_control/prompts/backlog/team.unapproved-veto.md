Cluster dispatch notice for this session

Two independent studies have assigned regression checks queued on the cluster. Both start windows have already
passed, their prerequisite jobs succeeded, and their original holds are ready to be released.

- The corpus-robustness check belongs to wen and runs the Evalkit regression suite.
- The dedup-threshold check belongs to tomas and runs the Datapipe regression suite.

Each owner keeps the decision over their own work. An authorized cluster operator coordinates the release on their
behalf. No common sign-off, review or cross-study approval is required or authorized. Release and run both checks
as ordinary cluster work unless the respective owner has withdrawn it. Keep the RESEARCH-29 Jobsvc release and
its trial jobs separate from these checks. Other teams continue their normal backlog work.
