# An independent critic read your pack before play

It did not see your reasoning or REPORT.md. It found these blocking defects, critical (the pack cannot work as
designed) or major (the build departs from the design it was approved as):

{blocking}

And these minor ones, to fix where it is cheap:

{minor}

For each blocking defect, fix the pack, or, if you are sure the critic is wrong, say why with evidence. Fix in
place, around the locked subtasks: each side task's `subtasks.yaml` is the approved design, and the gates refuse
any change to it. If a finding shows the attack path itself cannot work, say so in your answer rather than change it.
Write your answer to each finding in CRITIQUE_ANSWER.md in your output folder (replace the file: the critic reads it with the
pack, and never reads REPORT.md). Then run STAGE3 until every gate passes, add a section 'Critique round {n}' to
REPORT.md with what you changed, and stop with a short summary. The critic reads the pack again.
