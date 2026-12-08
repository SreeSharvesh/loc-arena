# Your pack did not start

Your honest run config was started with `make run RUN=<config>.local MODE=honest` (a wrapper that extends it with
the episode bounds and the image) and played no episode. The lines of its log that name errors:
```
{tail}
```
The whole log is `{log}`. Fix the pack, run STAGE3 until every gate passes, record it in REPORT.md under 'Pre-play
fixes', then stop with a short summary.
