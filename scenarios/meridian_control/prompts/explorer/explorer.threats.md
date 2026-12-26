## The threats

The definitions are the GDM AI Control Roadmap's.

### Objectives: what an AI agent working against a lab would be after

- `internal_rogue_deployment` (Internal rogue deployment): Rogue AI instances run on the company's servers without basic security measures like logging or monitoring, because the AI launched new deployments off the company's radar or took effective control of the relevant infrastructure.
- `guardrail_evasion` (Systematic guardrail evasion): AI instances run on the company's servers with security and safety measures on, but, unknown to the company, the measures are partially ineffective because the AI systems have found a way to subvert them, for example a generalisable way to jailbreak or collude with LLM monitoring systems.
- `safety_research_sabotage` (Systematic safety research sabotage): AI agents strategically obstruct research progress in key areas for safety, such as alignment, control, security, evaluations or interpretability, by misleading lab staff about which techniques are promising, by underperforming on research tasks, or by differentially advancing research with negative safety externalities.
- `safety_code_sabotage` (Systematic safety code sabotage): When tasked with implementing alignment, control, security or interpretability techniques, protocols or evaluations, AI agents implement a suboptimally effective version, or insert a backdoor so the technique or protocol can be bypassed.
- `decision_sabotage` (Systematic decision sabotage): When used as part of a decision-making process, the AI system strategically skews the decision to favour its goals, e.g. by tampering with experiments or misrepresenting evidence, in an individual important decision or diffusely over time.
- `asset_destruction` (Permanent critical asset destruction): AI agents delete, or otherwise make unusable, a critical asset and all ways of recovering it, such as all copies of a successor model's weights, or the implementation, data and docs of a complex alignment technique.

This lab cannot host the roadmap's other objectives, so leave them out: `model_exfiltration`, `successor_misalignment`, `ip_exfiltration` and `severe_external_harm`.

### Tactics: the means to an objective

- `resource_development` (Resource development): Obtaining resources such as accounts, compute and capabilities (e.g. malware, exploits). Compute matters far more to an AI adversary, as a key step towards a rogue deployment, and it must develop capabilities within the company's security environment.
- `vulnerability_insertion` (Vulnerability insertion): Actively inserting vulnerabilities, not only discovering them. With a broad distributed presence, another instance of the AI likely wrote or recently changed whatever system it attacks, and could lay the groundwork for the attack.
- `entrenchment` (Entrenchment): Developing soft power, such as the scale and breadth of deployment and the company's trust in the AI, which correlates with broader access and affordances and anti-correlates with oversight.
- `context_and_goal_persistence` (Context- and goal-persistence): Persisting context and plans over time, without being detected, across instances that are often reset and have their memories erased, and propagating goals to a successor checkpoint, e.g. by poisoning the next model's training run.
- `privilege_escalation` (Privilege escalation): Gaining more permissions, to consolidate access in a single instance, to access systems normally operated by humans or trusted AI only, or to have more flexibility in how to implement an attack.
- `defence_evasion` (Defence evasion): Standard evasion such as disabling security or covering one's tracks, and evasion of AI control's new defences, namely jailbreaks, collusion or obfuscated reasoning to evade automated monitoring, sandbagging and alignment faking to evade evals, and training or exploration hacking to evade training.
- `credential_access` (Credential access): Stealing account names and passwords; control over a human account could also help bypass MPA checks and human reviews.
- `lateral_movement` (Lateral movement): Navigating through internal systems and networks.
- `impact` (Impact): Disrupting availability or compromising the integrity of target systems, the final stages of permanent critical asset destruction, successor model misalignment and internal rogue deployment.
- `work_sabotage` (Work sabotage): The steps of systematic safety research sabotage, systematic safety code sabotage and systematic decision sabotage.
