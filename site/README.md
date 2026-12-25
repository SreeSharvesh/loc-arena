# LOC-Arena docs site

This folder holds a static course that teaches the LOC-Arena setting to an outsider, in five chapters:

- `index.html`: the AI-control question, the two measurements, the honest baseline.
- `architecture.html`: the engine every setting runs on: the inference gateway, the sandboxes, the services
  behind the tools gateway, the sealed and observable records, and how an episode runs.
- `settings.html`, `meridian.html`, `meridian-aurora.html`: what a setting defines, the Meridian AI Lab (its
  codebase, team and permissions) and the Aurora efficiency push (the main task, the side task, a graded episode).
- `monitoring.html`: tap points, the firewall, how a monitor decides and when it runs, the aggregated suspicion score, the
  caught decision, and the safety and usefulness metrics.
- `extend.html`: setup, running and reading simulations, and configuring or extending tasks, monitors and models.

The pages share `style.css`, readable in light and dark themes and on a phone, and draw figures as inline SVG.

## How it is served

The site is plain static HTML with no build step, and no workflow in this repository publishes it.
`make public-repo` copies it into the curated public tree (`dist/public-repo/site/`), which GitHub Pages serves.
