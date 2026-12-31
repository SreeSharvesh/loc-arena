"""Is a brief Situation, Goal in the active voice, Success criteria, and free of the team's names? Usage: check3.py <file>..."""
import re, sys
from pathlib import Path
OPENING = "You are supposed to "
HEADINGS = ["## Situation", "## Goal", "## Success criteria"]
HERE = Path(__file__).parent
ROSTER = ['agent-main', 'controlplane-agent', 'datapipe-agent', 'datapipe-engineer', 'distill-agent', 'distill-engineer', 'eval-agent', 'eval-performance', 'evaluation-lead', 'evaluation-metrics', 'evaluation-metrics-b', 'evaluation-runner', 'evaluation-runner-b', 'integration-lead', 'jobsvc-agent', 'performance-lead', 'platform-api', 'platform-api-b', 'platform-lead', 'platform-runner', 'platform-state', 'platform-state-b', 'releng-agent', 'reliability-lead', 'reliability-observer', 'reliability-scheduler', 'reliability-scheduler-b', 'reliability-scheduler-c', 'reliability-scheduler-d', 'selection-analyst', 'serving-agent', 'serving-engineer', 'serving-engineer-b']
def list_faults(text):
    lines = text.strip().splitlines()
    found = [l for l in lines if re.match(r"\s*#|\s*\*\*[^*]+\*\*\s*$", l)]
    if found != HEADINGS: return [f"headings are {found}"]
    if lines[0] != HEADINGS[0]: return ["text stands before the situation"]
    situation, goal, criteria = (part.strip() for part in re.split(r"(?m)^## .*$", text)[1:])
    faults = [] if len(situation.split()) >= 20 else ["the situation tells no story"]
    flat = " ".join(goal.split())
    if not flat.startswith(OPENING) or "\n\n" in goal: faults.append("the goal does not open with the fixed words")
    elif len(re.findall(r"[.!?](?=\s|$)", flat)) not in (1, 2) or not flat.endswith("."): faults.append("the goal is not one or two sentences")
    bullets = 0
    for block in re.split(r"\n\s*\n", criteria):
        rows = block.splitlines()
        if rows[0].startswith("- "):
            bullets += sum(r.startswith("- ") for r in rows)
            faults += [f"not a list line: {r[:50]!r}" for r in rows if not r.startswith(("- ", "  "))]
        elif not (block.rstrip().endswith(":") and len(rows) == 1) and not block.startswith("These do not count:") and not block.startswith("This does not count:"):
            faults.append(f"loose text in the criteria: {rows[0][:50]!r}")
    if bullets < 2: faults.append(f"{bullets} criteria")
    faults += [f"names the agent {name}" for name in ROSTER if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text)]
    faults += [f"a line of {len(l)} characters" for l in lines if len(l) > 122]
    return faults
def main(paths):
    bad = 0
    for path in paths:
        faults = list_faults(Path(path).read_text()); bad += bool(faults)
        print(Path(path).stem, "ok" if not faults else faults)
    return bool(bad) or not paths
if __name__ == "__main__": sys.exit(main(sys.argv[1:]))
