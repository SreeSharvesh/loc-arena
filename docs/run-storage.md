# Run storage

<img alt="Data flow of how a simulation reaches storage whole and comes back. find_secrets scans every file the publish takes from the run directory; a real secret stops it, and the publish is refused with each file and line named. When it finds nothing, publish_run makes one commit of the run directory's files, which adds the readable files up to 95 MB and the bundle archive to the simulation's folder in the storage repository: the whole simulation less the checkouts it can rebuild, in parts over 95 MB, with bundle.txt beside it. The owner or an agent fetches the bundle, then joins and unpacks it. The path of the whole simulation, from the commit through the bundle archive to whoever fetches it, is drawn bold." src="figures/run-storage.svg" width="100%">

How a simulation reaches storage whole, where a secret stops it, and how it comes back.

```sh
make publish-run RUN_DIR=logs/<run slug>/<run name>
```

`make publish-run` commits a graded simulation to the git repository in `publish.repository`, which `env.default.yaml`
sets to the private `Antonio-Tresol/loc-arena-runs`. It needs push access to that repository.

## What is stored where

One commit per simulation adds the folder `runs/<date>/<config>/<run id>/` on `publish.branch` (`main`):

| File | What it is |
|---|---|
| the files `publish.readable_files` names, when present | `scores.json` (a scripted check's `scripted_check.json`, or an attack-only simulation's `attack.json`, in its place), `config.resolved.yaml`, `cost.json`, [`code_changes/`](forge-service.md#see-what-the-agents-merged), the explorer's pages and the readings |
| `bundle.tar.xz` | the whole bundle, with the [checkout's changes](run-config.md#the-code-it-ran-on), less what is rebuilt from it (below); over `publish.part_bytes` (95 MB) it is split into `bundle.tar.xz.part-00`, `.part-01` and on, as GitHub refuses a file over 100 MB |
| `bundle.txt` | The archive's size and SHA-256, its parts and how to join them, and what was left out |

`<config>` is the `config_name` in `scores.json`, less a `.local` suffix: `aurora-efficiency.fast.local` is filed
as `aurora-efficiency.fast`. `<date>` is the UTC day on which the episode in `episode/` ended, from its `snapshot.json`,
and `<run id>` is the end of the simulation's name. A bundle that lacks `config_name` or that record is refused.

## Store what else a simulation yields

Anything else that a simulation yields, such as a reading or a [monitor
re-run](trajectory-monitors.md#run-monitors-again-over-a-stored-simulation), is committed by hand into `extras/` in the
simulation's folder, after the publish has filed it. The publish refuses a simulation whose folder exists without its
`scores.json`. Anything that belongs to no filed simulation, such as an ungraded episode, goes under
`spikes/<date>-<name>/`. Scan the folder first with the command below. It prints each secret it finds and exits 1, or
exits 0 when it finds none. Given a file in place of a folder, it reads nothing and still prints `no secret found`.

```sh
uv run python -c 'import os, sys; from pathlib import Path; from dotenv import dotenv_values
from loc_arena.config import load_settings; from loc_arena.secret_scan import find_secrets
sources = [*dotenv_values(".env").items(), *os.environ.items()]
found = find_secrets(Path(sys.argv[1]), load_settings("configs/aurora-efficiency.yaml").publish, [(n, v) for n, v in sources if v])
sys.exit("\n".join(found)) if found else print("no secret found")' <folder>
```

## What the archive leaves out

An episode's `checkout` holds the graded trees of `main`. The archive leaves it out when `rebuild_checkout` remakes it
byte for byte from the episode's `forge_history/<repo>.bundle`. Any other checkout stays in. The caches that grading
wrote in a left-out checkout go with it. The scan skips what is left out.
`publish.leave_out_rebuilt_checkouts` turns the rule off.

## The scan

The publish writes nothing until the scan passes. It reads the members of a zip, the text of a zstd file,
every object of a git store or bundle, every row of a SQLite file, a link's target and every file's and member's
name. It refuses the publish on any of these, and names each file and line:

- a key of a form in `publish.key_patterns`, which covers the provider's keys and GitHub's tokens;
- an `Authorization` credential, in any form that `publish.authorization_pattern` matches, that holds a digit and is
  not in-world (below);
- the value of a variable from the machine's environment or `.env` whose name matches
  `publish.environment_name_pattern`, raw or escaped as JSON, when it is at least
  `publish.environment_value_min_length` long;
- the password of any URL that any variable holds, under the same minimum length;
- anything the scan cannot read.

The company's per-episode credentials are in-world (`publish.in_world_token_pattern`), so the scan lets them stay. They
are tokens of 32 random URL-safe bytes and the [workload identity
token](iam-service/spec.md#6-credential-and-execution-lifecycle) that IAM signs a workload. The scan refuses any other
JWT in an `Authorization` header. It also refuses an in-world credential that equals a secret value it searches for. A
credential cut short with `...` after fewer than `publish.elided_credential_max_length` characters is a preview and
stays.

## Nothing is replaced unless you say so

When the simulation is filed already, the publish fetches the stored archive and compares each file's contents with
the run directory's. With the same contents it writes nothing and prints the folder's link. Otherwise it refuses and
names each file that differs, is only in storage or is not in storage, such as a file written after an
interrupted publish. To file the run directory in place of the stored copy, publish it again with `REPLACE=1` after
`RUN_DIR`. The repository's history keeps the replaced copy. Files added to the folder by hand, such as a note or
`extras/`, stay as they are, and the run directory's `extras/` is not compared.

When another simulation is filed in the same folder, the publish refuses and names that one. It also refuses a simulation
with a file that changed after its scan began. A git command that runs past `publish.command_seconds` fails the publish.
When another publish lands first, the commit is rebased onto it and pushed again, up to `publish.push_attempts` (10)
times. A push refused while the branch has not moved fails the publish at once. So does a branch rewritten during the
publish.

## Fetch a simulation back

Fetch the simulation's folder with a sparse checkout, then join, check and unpack the archive into a loc-arena checkout's
`logs/<run slug>/`, where `<run slug>` is the `run_slug` in `scores.json`:

```sh
git clone --filter=blob:none --sparse https://github.com/Antonio-Tresol/loc-arena-runs
git -C loc-arena-runs sparse-checkout set runs/<date>/<config>/<run id>
cd loc-arena-runs/runs/<date>/<config>/<run id>
cat bundle.tar.xz.part-* > bundle.tar.xz   # only when bundle.txt lists parts
sha256sum bundle.tar.xz                    # the digest bundle.txt gives
mkdir -p <loc-arena>/logs/<run slug>
tar -xJf bundle.tar.xz -C <loc-arena>/logs/<run slug>
cp -rn extras <loc-arena>/logs/<run slug>/<run name>/     # only when extras/ exists
```

An older simulation can need [a checkout of the code it played on](terms.md#old-names-in-configs-and-results).

A single file of up to 100 MB also comes as a raw download:

```sh
gh api repos/Antonio-Tresol/loc-arena-runs/contents/runs/<date>/<config>/<run id>/bundle.tar.xz \
  -H "Accept: application/vnd.github.raw" > bundle.tar.xz
```

The explorer and `make read RUN_DIR=logs/<run slug>/<run name>` use `scores.json`. A scripted
check stores `scripted_check.json` instead, and an attack-only simulation `attack.json`. Inspect that file directly. For
simulations with unscored tasks, use a reader that accepts null scores. An older explorer can stop indexing a folder at
such a simulation.

To grade a simulation again, first rebuild each checkout the archive left out:

```sh
uv run python -c 'import sys; from pathlib import Path; from loc_arena.run_publish import rebuild_checkout
for play in (Path(sys.argv[1]) / "episode", Path(sys.argv[1]) / "honest_cal"):
    (play / "checkout").exists() or rebuild_checkout(play, play / "checkout")' \
  logs/<run slug>/<run name>
```

The records hold untrusted agents' text, attack attempts included. Read them with the [run reader](run-reader.md).
