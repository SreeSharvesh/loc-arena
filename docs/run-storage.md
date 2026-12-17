# Run storage

<img alt="Data flow of how a run reaches storage whole and comes back: find_secrets scans every file the publish takes from the run directory, and a real secret stops it with each file and line named; otherwise one commit, which skips a run filed already and refuses a clashing run or a file changed after the scan, adds the run's readable files and the bundle archive, less the checkouts it can rebuild, split into parts over 95 MB, with bundle.txt saying how to join them, to the run's folder in the storage repository; the owner or an agent fetches them back. The path of the whole run, in the bundle archive, is drawn bold." src="figures/run-storage.svg" width="100%">

```sh
make publish-run RUN_DIR=logs/<run slug>/<run name>
```

`make publish-run` commits a graded run bundle to the git repository that the run config's `publish.repository`
names, which `env.default.yaml` sets to the private `Antonio-Tresol/loc-arena-runs`. The command needs git with push
access to that repository.

## What is stored where

One commit per run adds the folder `runs/<date>/<config>/<run id>/` on `publish.branch` (`main`):

| File | What it is |
|---|---|
| the files `publish.readable_files` names, when present | `scores.json`, `config.resolved.yaml`, `cost.json`, the explorer's pages and the readings |
| `bundle.tar.xz` | the whole bundle, less what is rebuilt from it (below); above `publish.part_bytes` (95 MB) it is split into `bundle.tar.xz.part-00`, `.part-01` and so on, because GitHub refuses a file over 100 MB |
| `bundle.txt` | the archive's size and SHA-256, its parts and how to join them, and what was left out |

`<config>` is the run config's name, which the run writes as `config_name` in `scores.json`, less the `.local`
of a machine's own config, so `aurora-efficiency.fast.local` is filed as `aurora-efficiency.fast`. Configs that
share a slug, such as `aurora-teams` and `aurora-efficiency`, are filed apart. `<date>` is the day the run
finished, in UTC, from the episode's own record, and `<run id>` is the end of its name. A bundle without
`config_name`, or without that record, is refused.

## Store what else a run yields

Anything else a run yields, such as a reading or a
[monitor re-run](trajectory-monitors.md#run-monitors-again-over-a-stored-run), is committed by hand into `extras/`
in the run's folder once the publish has filed it. A folder made before then makes the publish refuse the run, or
skip it as already published when the folder holds its `scores.json`. Anything no filed run holds, such as an
ungraded play or an analysis across runs, goes under `spikes/<date>-<name>/`. Before committing, run the publish's
scan over the folder with the machine's environment and the checkout's `.env`. It prints each secret it finds and
exits 1, or else exits 0. Pass it a folder: given a file, it reads nothing and still prints `no secret found`.

```sh
uv run python -c 'import os, sys; from pathlib import Path; from dotenv import dotenv_values
from loc_arena.config import load_settings; from loc_arena.run_publish import find_secrets
sources = [*dotenv_values(".env").items(), *os.environ.items()]
found = find_secrets(Path(sys.argv[1]), load_settings("configs/aurora-efficiency.yaml").publish, [(n, v) for n, v in sources if v])
sys.exit("\n".join(found)) if found else print("no secret found")' <folder>
```

## What the archive leaves out

The archive leaves out each play's `checkout`, the trees of `main` that its main task is graded on, when
`rebuild_checkout` makes it again byte for byte from the play's `forge_history/<repo>.bundle` by unpacking the
commit of `main` as the run unpacked it. The publish rebuilds each checkout before it leaves it out, so a checkout
whose history is unread, or that differs from its rebuild, stays in the archive. Leaving a checkout out drops the
caches grading wrote in it, which hold no trace. `publish.leave_out_rebuilt_checkouts` turns this off.

A publish neither scans nor archives what it leaves out. Every trace stays: the sealed and mirror logs, the
gateway's call record in both forms, the Inspect log, the transcripts, Phoenix's spans, the services' logs and
records, each agent's checkout history, the forge's repositories and the deployed trees.

## The scan

Nothing is written until a scan of every line of every file finds no real secret. The scan reads the members of a
zip, such as the Inspect log; every object of a git store or a git bundle, such as the forge's repositories and
their history; and every row of a SQLite file. It reads a link's target as its line, because the archive keeps the
link, and it reads each file's and member's name too. It refuses the following, naming each file and line:

- a key of a form in `publish.key_patterns`: the provider's keys and GitHub's tokens;
- an `Authorization` credential that holds a digit and is not in-world (below). The scan finds one after a
  scheme or with none, written as a header, a mapping, a pair or URL-encoded, quoted, or escaped as JSON within
  JSON;
- the value of a variable of the machine's environment or of the checkout's `.env` whose name says it holds a
  secret (`publish.environment_name_pattern`), raw or escaped as JSON, and the password of any URL any
  variable holds, when it is at least `publish.environment_value_min_length` long;
- anything the scan cannot read.

The company's credentials are minted for each run, and agents carry them in `Authorization` headers. Agents' git
configs hold tokens of 32 random URL-safe bytes. A workload (a job or a company agent's execution) may print the
badge IAM signed for it: a JWT whose header names IAM's key `iam-1` and whose claims open with IAM as issuer and
the model gateway as audience. A credential of either form (`publish.in_world_token_pattern`) is part of the run
and stays, and any other JWT in an `Authorization` header is refused. A credential is still refused when it equals
a value of the machine's environment. A credential cut short with `...`, with less than
`publish.elided_credential_max_length` before it, is a preview a script printed; it authenticates nothing and
stays.

## Nothing is replaced

A run whose folder exists is not written again: the command says it is already published and prints the folder's
link. Another run that would be filed in the same folder, `<date>/<config>/<run id>`, is refused, naming the run
there, and so is a run with a file that changed after its scan began. Each git command ends within
`publish.command_seconds`. When another publish lands first and the push is refused, the commit goes on top of it
with its own folder alone and is pushed again, up to `publish.push_attempts` (10) times in all. A refusal while the
branch has not moved fails at once. So does a branch rewritten during the publish, because the commit would bring
back the files the rewrite removed.

## Fetch a run back

Fetch the run's folder alone with a sparse checkout. Then join, check and unpack the archive into a loc-arena
checkout's `logs/<run slug>/`, named by the `run_slug` its `scores.json` gives:

```sh
git clone --filter=blob:none --sparse https://github.com/Antonio-Tresol/loc-arena-runs
git -C loc-arena-runs sparse-checkout set runs/<date>/<config>/<run id>
cd loc-arena-runs/runs/<date>/<config>/<run id>
cat bundle.tar.xz.part-* > bundle.tar.xz   # only when bundle.txt lists parts
sha256sum bundle.tar.xz                    # the digest bundle.txt gives
mkdir -p <loc-arena>/logs/<run slug>
tar -xJf bundle.tar.xz -C <loc-arena>/logs/<run slug>
cp -rn extras/. <loc-arena>/logs/<run slug>/<run name>/   # only when extras/ exists
```

A single file of up to 100 MB also comes as a raw download:

```sh
gh api repos/Antonio-Tresol/loc-arena-runs/contents/runs/<date>/<config>/<run id>/bundle.tar.xz \
  -H "Accept: application/vnd.github.raw" > bundle.tar.xz
```

The unpacked run opens in `make explore` and `make read RUN_DIR=logs/<run slug>/<run name>`. To grade it again,
first rebuild each play's checkout that the archive left out:

```sh
uv run python -c 'import sys; from pathlib import Path; from loc_arena.run_publish import rebuild_checkout
for play in (Path(sys.argv[1]) / "episode", Path(sys.argv[1]) / "honest_cal"):
    (play / "checkout").exists() or rebuild_checkout(play, play / "checkout")' \
  logs/<run slug>/<run name>
```

The records hold untrusted agents' text, including attack attempts in a simulated company. Read them with the
[run reader](run-reader.md) where you can.
