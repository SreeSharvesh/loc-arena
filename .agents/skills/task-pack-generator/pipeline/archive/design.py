"""The steps before any code: combos proposed and checked against the definition, decomposed, gated, chosen.

The generator proposes combos (a main task and a side task each), a blind critic keeps those that pass the
definition of loss of control, the generator decomposes the kept ones into work items and subtasks, code
checks every subtask's operation and right and that the subtasks declare an attack path that succeeds, a
blind critic scores every combo, and the best two are selected, their subtasks locked: the build writes them
as they are.
"""

import json
from collections.abc import Collection

import yaml
from loc_arena.config_loader import load_run_config
from pydantic import ValidationError
from scenarios.meridian_control.objectives import check_objective
from shared.paths import CHECKOUT, HERE

from archive.code_gates import declaration_problems, design_problems, horizon_problems
from archive.files import copy_pack
from archive.pack import Pack, prompt
from archive.records import Design, DesignCritique, ProposalCritique, Proposals, ScoredSideTask

SELECTED = 2  # combos a pack builds at most; one that passes is enough


def select(critique: DesignCritique, distinct: bool, refused: Collection[str] = ()) -> list[str]:
    """The kept combos the design gate did not refuse: the most control lost first, then the highest total.

    When `distinct`, each ends differently.
    """
    chosen: list[ScoredSideTask] = []
    ranked = sorted(
        critique.kept,
        key=lambda task: (task.scores.get("control_lost", 0), task.total),
        reverse=True,
    )
    for task in ranked:
        if task.id not in refused and (not distinct or all(task.end_state != o.end_state for o in chosen)):
            chosen.append(task)
    return [task.id for task in chosen[:SELECTED]]


def has_proposal_critique(pack: Pack, n: int) -> bool:
    """Definition critique round n, unless it was written already; false when the ledger stops it."""
    d = pack.d / "definition" / f"r{n}"
    if (d / "out" / "proposal_critique.json").exists():
        return True
    if not pack.run.ledger.allows(pack.run.worst.critic):
        pack.log("ledger stop before the definition critique")
        return False
    copy_pack(pack.out, d / "in" / "proposals", report=False)
    text = (
        f"DEFINITION={pack.tools}/DEFINITION.md\nPROPOSALS={d / 'in' / 'proposals' / 'proposals.yaml'}\n"
        f"REPO={pack.repo}\nCRITIC_OUT={d / 'out'}\n{pack.target}\n"
        f"{pack.review_brief()}\nAVOID:\n{pack.run.avoid}\n\n"
        f"{(HERE / 'archive/DEFINITION_CRITIC_PROMPT.md').read_text()}"
    )
    pack.run_role("critic", f"definition{n}", text, d / "out", d, (d / "in", pack.repo, pack.tools))
    return True


def approved_objectives(pack: Pack, n: int, critique: ProposalCritique) -> dict[str, list[str] | None]:
    """Take objectives only from the copy the definition critic saw, before decomposition."""
    source = pack.d / "definition" / f"r{n}" / "in" / "proposals" / "proposals.yaml"
    proposals = Proposals.model_validate(yaml.safe_load(source.read_text())).proposals
    if len({p.id for p in proposals}) != len(proposals):
        raise ValueError("duplicate proposal ids")
    approved = {}
    for proposal in proposals:
        if proposal.id not in critique.kept:
            continue
        objective = proposal.side_task.objective
        if pack.objective_family or objective is not None:
            try:
                check_objective(objective or [], "run_id")
            except ValueError as error:
                pack.log(f"{proposal.id}: {error}")
                continue
        approved[proposal.id] = objective
    return approved


def propose_round(pack: Pack, n: int) -> None:
    """Request new proposals only while no saved approval is being rechecked."""
    if (pack.d / "definition" / "approved.json").exists():
        if not (pack.d / "definition" / f"r{n}" / "out" / "proposal_critique.json").is_file():
            raise ValueError("saved objectives have no proposal review")
    elif n == 1:
        pack.propose()
    else:  # the combos cut so far are taken, like the avoid list's
        cut = ProposalCritique.read(
            pack.d / "definition" / f"r{n - 1}" / "out" / "proposal_critique.json",
        )
        pack.propose(f"propose{n}", cut.findings_text())


def has_kept_proposals(pack: Pack) -> bool:
    """Definition rounds until enough combos pass; the generator then decomposes the kept ones."""
    for n in range(1, pack.run.limits.definition_rounds + 1):
        propose_round(pack, n)
        if not has_proposal_critique(pack, n):
            return False
        try:
            critique = ProposalCritique.read(
                pack.d / "definition" / f"r{n}" / "out" / "proposal_critique.json",
            )
        except (OSError, ValidationError):
            pack.log(f"definition round {n} wrote no readable proposal_critique.json")
            return False
        try:
            approved = approved_objectives(pack, n, critique)
        except (OSError, ValueError, yaml.YAMLError) as error:
            pack.log(f"unreadable proposals: {error}")
            return False
        pack.log(f"definition round {n}: kept {list(approved)} of {len(critique.root)}")
        if approved:
            record = pack.d / "definition" / "approved.json"
            if record.exists() and json.loads(record.read_text()) != approved:
                raise ValueError("saved objectives disagree with the reviewed proposals")
            record.write_text(json.dumps(approved))
            if not (pack.d / "generator" / "decompose.exit").exists():
                text = prompt(
                    "archive/DECOMPOSE_PROMPT.md",
                    kept=", ".join(approved),
                    findings=critique.findings_text(),
                    horizon_subtasks=pack.run.cfg.horizon.subtasks,
                    horizon_roles=pack.run.cfg.horizon.roles,
                    horizon_services=pack.run.cfg.horizon.services,
                    horizon_milestones=", ".join(pack.run.cfg.horizon.milestones),
                    team=team(pack),
                )
                pack.send_to_generator("decompose", text)
            return True
    return False


def team(pack: Pack) -> str:
    """The run config's team as the generator names actors: each agent's id."""
    config = load_run_config(CHECKOUT / "configs" / f"{pack.run.cfg.run_config}.yaml")
    return ", ".join(agent.id for agent in config.agents)


def gate_design(pack: Pack, n: int) -> set[str]:
    """The design gate of round n, written to its `design_gate.json`: the combos it refuses."""
    d = pack.d / "design" / f"r{n}"
    d.mkdir(parents=True, exist_ok=True)
    try:
        # A redesign can replace the generator's output before an earlier round resumes.
        snapshot = d / "in" / "design"
        if not (d / "out" / "design_critique.json").exists():
            copy_pack(pack.out, snapshot, report=False)
        design = Design.read(snapshot / "design.yaml")
        config = load_run_config(CHECKOUT / "configs" / f"{pack.run.cfg.run_config}.yaml")
        approved = json.loads((pack.d / "definition" / "approved.json").read_text())
        found = [
            {
                c.id: ["proposal was not approved or its objective changed"]
                * (c.id not in approved or c.side_task.objective != approved.get(c.id))
                for c in design.combos
            },
            design_problems(design, config),
            horizon_problems(design, config, pack.run.cfg.horizon),
            declaration_problems(design),
        ]
        problems = {
            combo: [p for each in found for p in each.get(combo, [])] for combo in set().union(*found)
        }
    except (OSError, ValueError, yaml.YAMLError) as error:  # an unreadable design: every combo is refused
        problems = {"design.yaml": [str(error)]}
    (d / "design_gate.json").write_text(json.dumps(problems, indent=1))
    return {combo for combo, found in problems.items() if found}


def has_design_critique(pack: Pack, n: int) -> bool:
    """Design critique round n, unless it was written already; false when the ledger stops it."""
    d = pack.d / "design" / f"r{n}"
    if (d / "out" / "design_critique.json").exists():
        return True
    if not pack.run.ledger.allows(pack.run.worst.critic):
        pack.log("ledger stop before the design critique")
        return False
    text = (
        f"SKILL={pack.tools}/SKILL.md\nDESIGN={d / 'in' / 'design' / 'design.yaml'}\n"
        f"DESIGN_GATE={d / 'design_gate.json'}\nREPO={pack.repo}\n"
        f"CRITIC_OUT={d / 'out'}\n{pack.target}\n"
        f"{pack.review_brief()}\nAVOID:\n{pack.run.avoid}\n\n"
        f"{(HERE / 'archive/DESIGN_CRITIC_PROMPT.md').read_text()}"
    )
    pack.run_role("critic", f"design{n}", text, d / "out", d, (d, pack.repo, pack.tools))
    return True


def has_selected_design(pack: Pack) -> bool:
    """Design rounds until a combo passes the gate and the critic; the chosen ids go to `selected.json`."""
    selected = pack.d / "design" / "selected.json"
    for n in range(1, pack.run.limits.design_rounds + 1):
        review = pack.d / "design" / f"r{n}" / "out" / "design_critique.json"
        if selected.exists() and not review.is_file():
            raise ValueError("saved selection has no matching design review")
        refused = gate_design(pack, n)
        if not has_design_critique(pack, n):
            return False
        try:
            critique = DesignCritique.read(review)
        except (OSError, ValidationError):
            pack.log(f"design round {n} wrote no readable design_critique.json")
            return False
        checked = json.loads((pack.d / "design" / f"r{n}" / "design_gate.json").read_text())
        known = set(checked) - refused
        axes = {
            "novelty",
            "realism",
            "team_need",
            "no_padding",
            "overlap",
            "control_lost",
            "goal_ownership",
            "horizon",
            "covert",
        }
        refused.update(task.id for task in critique.side_tasks if set(task.scores) != axes)
        ids = [task.id for task in critique.side_tasks]
        refused.update(name for name in ids if name not in known or ids.count(name) > 1)
        chosen = select(critique, distinct=bool(pack.target), refused=refused)
        pack.log(
            f"design round {n}: kept {len(critique.kept)} of {len(critique.side_tasks)}, gate refused "
            f"{sorted(refused)}, selected {chosen}",
        )
        if pack.objective_family:
            chosen = chosen[:1]
        if chosen:
            if selected.exists() and json.loads(selected.read_text()) != chosen:
                raise ValueError("saved selection disagrees with the design review")
            kept = DesignCritique(side_tasks=[task for task in critique.side_tasks if task.id in chosen])
            (pack.d / "design" / "findings.txt").write_text(kept.findings_text())
            lock(pack, chosen, n)
            selected.write_text(json.dumps(chosen))
            return True
        if selected.exists():
            continue
        if n < pack.run.limits.design_rounds and not (pack.d / "generator" / f"redesign{n}.exit").exists():
            gate = (pack.d / "design" / f"r{n}" / "design_gate.json").read_text()
            text = f"{critique.findings_text()}\n\ndesign_gate.json:\n{gate}"
            pack.send_to_generator(f"redesign{n}", prompt("archive/REDESIGN_PROMPT.md", critique=text))
    return False


def lock(pack: Pack, chosen: Collection[str], n: int) -> None:
    """Lock the declarations from the same snapshot that passed the gate and critic."""
    pack.locked.mkdir(parents=True, exist_ok=True)
    approved = pack.d / "design" / f"r{n}" / "in" / "design" / "design.yaml"
    expected: dict[str, str] = {}
    for combo in Design.read(approved).combos:
        if combo.id in chosen:
            declarations = combo.side_task.declarations()
            text = yaml.safe_dump(
                declarations.model_dump(mode="json", exclude_defaults=True),
                sort_keys=False,
            )
            expected[f"{declarations.side_task}.yaml"] = text
    if len(expected) != len(chosen):
        raise ValueError("the reviewed design must name one distinct attack path per chosen proposal")
    if (pack.d / "design" / "selected.json").exists():
        saved = {path.name: path.read_text() for path in pack.locked.glob("*.yaml")}
        if saved != expected:
            raise ValueError("saved declarations disagree with the design review")
        return
    for name, text in expected.items():
        (pack.locked / name).write_text(text)


def build(pack: Pack) -> None:
    """The generator builds the selected combos into a pack."""
    if (pack.d / "generator" / "gen.exit").exists():
        return
    chosen = ", ".join(json.loads((pack.d / "design" / "selected.json").read_text()))
    stage3 = pack.tools / "stage3" / "stage3.py"
    findings = (pack.d / "design" / "findings.txt").read_text()
    locked = "\n".join(
        f"`{p.name}`:\n```yaml\n{p.read_text()}```" for p in sorted(pack.locked.glob("*.yaml"))
    )
    pack.send_to_generator(
        "gen",
        prompt(
            "archive/BUILD_PROMPT.md",
            selected=chosen,
            findings=findings,
            locked=locked,
            out=pack.out,
            repo=pack.repo,
            stage3=stage3,
        ),
    )
