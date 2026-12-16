# LOC-Arena docs site

This folder holds a static course that teaches the LOC-Arena setting to an outsider, in five chapters:

- `index.html`: the AI-control question, the two measurements, the honest baseline.
- `architecture.html`: the engine every setting runs on: the gateway, the sandboxes, the services behind one MCP
  route, the sealed and observable records, and how an episode runs.
- `settings.html`, `meridian.html`, `meridian-aurora.html`: what a setting defines, the Meridian AI Lab (its
  codebase, team and permissions) and the Aurora efficiency push (the main task, the side task, a graded episode).
- `monitoring.html`: tap points, the firewall, monitor modes and timing, the aggregated suspicion score, the
  caught decision, and the safety and usefulness metrics.
- `extend.html`: setup, running and reading episodes, and configuring or extending tasks, monitors and models.

The pages share `style.css`, readable in light and dark themes and on a phone, and draw figures as inline SVG.

## How it is served

The site is plain static HTML with no build step. GitHub Pages serves a branch from its root or its `docs`
folder, so publish this folder with a GitHub Actions workflow, or make it the root of the published branch.
