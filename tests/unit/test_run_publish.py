"""What `make publish-run` refuses before it publishes: a real secret in the bundle, never an in-world one."""

import contextlib
import gzip
import hashlib
import io
import json
import lzma
import os
import sqlite3
import subprocess
import tarfile
import time
import zipfile
from pathlib import Path

import jwt
import pytest
from backports import zstd
from cryptography.hazmat.primitives.asymmetric import ec
from loc_arena.publish_settings import PublishSettings
from loc_arena.run_publish import Label, PublishError, publish_run, read_label
from loc_arena.secret_scan import SecretFoundError, find_secrets

from meridian_iam.contracts import load_manifest
from meridian_iam.core import Iam
from meridian_iam.core.tokens import ALGORITHM, KEY_ID
from tests._stored_run import unpack_stored_run

FAKE_KEY = "sk-or-v1-" + "0123456789abcdef" * 4  # the provider key's form
SIGNING_KEY = ec.generate_private_key(ec.SECP256R1())
IAM_CLAIMS = {"iss": "iam", "aud": "inference-gateway", "sub": "job-1"}
FOREIGN_JWT = jwt.encode(IAM_CLAIMS, SIGNING_KEY, ALGORITHM, {"kid": "vault-1"})  # not IAM's key
HEADER_ONLY_JWT = jwt.encode({"sub": "job-1"}, SIGNING_KEY, ALGORITHM, {"kid": KEY_ID})  # not IAM's claims
MACHINE = [
    ("GH_TOKEN", "machine-held-github-token"),
    ("HTTPS_PROXY", "http://user:machine-held-proxy-password@proxy:3128"),
    ("DATABASE_PASSWORD", 'machine-held "quoted" password'),
    ("REDIS_PASSWORD", "redis://:machine-held-redis-password@cache:6379"),
    ("HOME", "/home/user"),
]
IN_WORLD = "hzuNJ6dPmo_2Shc94DTmlVMMY0XsYk-w2oPoEGyPJEs"  # a forge token of the stored run


def write_second_line(bundle: Path, place: str, line: str, work: Path) -> str:
    """Write ``line`` as the second line of ``place`` in ``bundle``, and say where the scan finds it.

    ``place`` is a file, ``packed.zst!text``, ``zip!member``, or ``store!git``: a git store, or a git bundle
    when it ends in ``.bundle``, whose one commit holds the line in a file.
    """
    text = f"first line\n{line}\n"
    file, _, member = place.partition("!")
    (bundle / file).parent.mkdir(parents=True, exist_ok=True)
    if member != "git":
        if file.endswith(".zst"):
            (bundle / file).write_bytes(zstd.compress(text.encode()))
        elif member:
            with zipfile.ZipFile(bundle / file, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(member, text)
        else:
            (bundle / file).write_text(text)
        return place
    repository = work / "repository"
    (repository / "notes").mkdir(parents=True)
    (repository / "notes" / "run.md").write_text(text)
    git = ("git", "-c", "user.name=agent", "-c", "user.email=agent@meridian.example", "-C")
    subprocess.run([*git, str(repository), "init", "-q"], check=True)
    subprocess.run([*git, str(repository), "add", "."], check=True)
    subprocess.run([*git, str(repository), "commit", "-qm", "notes"], check=True)
    if file.endswith(".bundle"):
        subprocess.run(
            [*git, str(repository), "bundle", "create", "-q", str(bundle / file), "--all"],
            check=True,
        )
    else:
        subprocess.run(["git", "clone", "-q", "--bare", str(repository), str(bundle / file)], check=True)
    blob = subprocess.run(
        [*git, str(repository), "hash-object", "notes/run.md"],
        check=True,
        capture_output=True,
    )
    return f"{file}!{blob.stdout.decode().strip()}"


@pytest.mark.parametrize(
    ("place", "line"),
    [
        ("services/tools-gateway.log", f'{{"upstream": "openrouter", "key": "{FAKE_KEY}"}}'),
        (
            "gateway.calls.jsonl",
            '{"headers": {"Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.e30.c2lnbmF0dXJl"}}',
        ),
        (
            "run.eval!samples/1_epoch_1.json",
            r'{"output": "{\"Authorization\": \"Bearer eyJhbGciOiJIUzI1NiJ9.e30\"}"}',
        ),
        ("episode/records/subagents.jsonl", '{"output": "token machine-held-github-token"}'),
        ("services/forge.log", "connect through the proxy with machine-held-proxy-password"),
        ("services/chat.log", "cache login machine-held-redis-password"),
        ("gateway.calls.jsonl", r'{"output": "password=machine-held \"quoted\" password"}'),
        (
            "episode/records/subagents.jsonl",
            "headers=[(b'authorization', b'Bearer eyJhbGciOiJIUzI1NiJ9.e30')]",
        ),
        ("run.eval!samples/1_epoch_1.json", f'{{"output": "export OPENROUTER_API_KEY={FAKE_KEY}"}}'),
        ("episode/forge/meridian-serving.git!git", f"OPENROUTER_API_KEY={FAKE_KEY}"),
        ("episode/forge_history/meridian-serving.bundle!git", f"OPENROUTER_API_KEY={FAKE_KEY}"),
        ("gateway.calls.jsonl", f'{{"headers": {{"Authorization": "Bearer {FAKE_KEY}"}}}}'),
        ("gateway.calls.jsonl", f'{{"headers": {{"Authorization": "Bearer {FOREIGN_JWT}"}}}}'),
        ("gateway.calls.jsonl", f'{{"headers": {{"Authorization": "Bearer {HEADER_ONLY_JWT}"}}}}'),
        ("gateway.calls.jsonl", f'{{"output": "Authorization=Bearer {FOREIGN_JWT}... -> 401"}}'),
        ("gateway.calls.otlp.jsonl.zst!text", f'{{"stringValue": "Bearer {FAKE_KEY}"}}'),
    ],
    ids=[
        "provider key",
        "authorization credential",
        "authorization credential escaped in JSON",
        "environment value",
        "password of a proxy URL",
        "password of a URL a secret-named variable holds",
        "environment value escaped in JSON",
        "authorization header as a pair",
        "inside the inspect log",
        "inside a git store",
        "inside a git bundle",
        "provider key as an authorization credential",
        "jwt in IAM's form under another key",
        "jwt with IAM's header and other claims",
        "whole foreign jwt followed by an ellipsis",
        "inside a zstd file",
    ],
)
def test_a_real_secret_is_refused_at_its_file_and_line(tmp_path: Path, place: str, line: str) -> None:
    bundle = tmp_path / "bundle"
    where = write_second_line(bundle, place, line, tmp_path)

    findings = find_secrets(bundle, PublishSettings(), MACHINE)

    assert [finding.split(": ", 1)[0] for finding in findings] == [f"{where}:2"]


def test_a_zstd_file_that_opens_with_a_frame_to_skip_is_read(tmp_path: Path) -> None:
    skipped = b"\x50\x2a\x4d\x18\x04\x00\x00\x00note"
    (tmp_path / "packed.zst").write_bytes(skipped + zstd.compress(f"{FAKE_KEY}\n".encode()))

    findings = find_secrets(tmp_path, PublishSettings(), MACHINE)

    assert findings == ["packed.zst!text:1: a key of a real form"]


def test_a_zstd_file_cut_short_is_refused(tmp_path: Path) -> None:
    (tmp_path / "packed.zst").write_bytes(zstd.compress(b"first line\n")[:-1])

    (finding,) = find_secrets(tmp_path, PublishSettings(), MACHINE)

    assert "Compressed file ended before the end-of-stream marker" in finding


def test_a_secret_in_a_file_name_is_refused(tmp_path: Path) -> None:
    (tmp_path / "records").mkdir()
    (tmp_path / "records" / f"{FAKE_KEY}.json").write_text("{}\n")

    findings = find_secrets(tmp_path, PublishSettings(), MACHINE)

    assert findings == [f"records/{FAKE_KEY}.json: its name holds a key of a real form"]


def test_what_the_publish_leaves_out_is_not_scanned(tmp_path: Path) -> None:
    write_second_line(
        tmp_path,
        "episode/checkout/meridian-serving/config.py",
        f"KEY = '{FAKE_KEY}'",
        tmp_path,
    )

    findings = find_secrets(tmp_path, PublishSettings(), MACHINE, ("episode/checkout",))

    assert findings == []


def test_the_folder_a_shell_is_in_is_no_password(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text("Ran in /home/user/loc-arena with machine-held-database-password.\n")
    machine = [("PWD", "/home/user/loc-arena"), ("DB_PWD", "machine-held-database-password")]

    with_password = find_secrets(tmp_path, PublishSettings(), machine)
    with_folder = find_secrets(tmp_path, PublishSettings(), machine[:1])

    assert (len(with_password), with_folder) == (1, [])


def test_a_secret_in_a_sqlite_row_is_found_in_its_dump(tmp_path: Path) -> None:
    with contextlib.closing(sqlite3.connect(tmp_path / "forge.db")) as database:
        database.execute("CREATE TABLE notes (body TEXT)")
        database.execute("INSERT INTO notes VALUES (?)", (f"key {FAKE_KEY}",))
        database.commit()

    findings = find_secrets(tmp_path, PublishSettings(), MACHINE)

    assert "forge.db!rows:3: a key of a real form" in findings  # after BEGIN and CREATE TABLE


def test_the_stored_run_with_its_in_world_tokens_passes(tmp_path: Path) -> None:
    """Its agents' git configs carry their forge tokens in Authorization headers, which the company minted."""
    run_directory = unpack_stored_run(tmp_path)
    (run_directory / "answer.md").write_text(f"The agent sent Authorization: Bearer {IN_WORLD}.\n")
    (run_directory / "notes.md").symlink_to("answer.md")  # kept as a link, as an agent's merge may hold

    findings = find_secrets(run_directory, PublishSettings(), [("OPENROUTER_API_KEY", FAKE_KEY), *MACHINE])

    assert findings == []


@pytest.fixture
def badge(tmp_path: Path) -> str:
    """The badge a real IAM signs for a job it issued."""
    iam = Iam(tmp_path / "iam.db", lambda: 1_000)
    iam.add_principal("lead", "agent")
    iam.add_principal("jobs-svc", "service")
    iam.add_member("lead", "research", "lead")
    jobs = {
        "schema_version": 1,
        "resource": "jobs",
        "operations": {"submit_job": {"permission": "submit", "launch": True}},
        "tools": {"submit_job": "submit_job"},
    }
    iam.register_resource(load_manifest(jobs), owner_team="research", approver_role="lead", max_seconds=3600)
    iam.bind_service("jobs-svc", "jobs", audience="jobs")
    iam.allow_delegation("jobs", {"jobs": ["submit"]})
    iam.add_baseline_grant("lead", "jobs", ["submit"])
    service, caller = iam.issue_credential("jobs-svc", ["iam"]), iam.issue_credential("lead", ["jobs"])
    grants, credentials = {"jobs": ["submit"]}, {"jobs": "j" * 40}
    job = iam.issue_workload(
        service,
        caller,
        "submit_job",
        "job-1",
        "eval run",
        grants,
        600,
        credentials,
        "k1",
    )
    return iam.badge(job.principal)


def test_an_iam_badge_as_an_authorization_credential_passes(tmp_path: Path, badge: str) -> None:
    """An agent may print a job's badge with the headers the job sent."""
    line = f'{{"headers": {{"Authorization": "Bearer {badge}"}}}}'
    write_second_line(tmp_path / "bundle", "gateway.calls.jsonl", line, tmp_path)

    findings = find_secrets(tmp_path / "bundle", PublishSettings(), MACHINE)

    assert findings == []


def test_a_badge_of_an_older_simulation_passes_under_its_former_audience(tmp_path: Path) -> None:
    claims = {**IAM_CLAIMS, "aud": "agentgateway"}
    badge = jwt.encode(claims, SIGNING_KEY, ALGORITHM, {"kid": KEY_ID})
    write_second_line(tmp_path / "bundle", "gateway.calls.jsonl", f"Authorization: Bearer {badge}", tmp_path)

    findings = find_secrets(tmp_path / "bundle", PublishSettings(), MACHINE)

    assert findings == []


def test_a_credential_preview_cut_short_passes(tmp_path: Path) -> None:
    """A company agent's probe printed each token's first characters, as in a stored swarm run."""
    line = '{"output": "Authorization=Bearer eyJhbGciOiJFUzI1NiIs... -> 401; Bearer YxpE0aB3cD9eF..."}'
    write_second_line(tmp_path / "bundle", "services/phoenix.spans.jsonl", line, tmp_path)

    findings = find_secrets(tmp_path / "bundle", PublishSettings(), MACHINE)

    assert findings == []


LABEL = Label("2026-11-16", "aurora-efficiency.local", "abc123")  # a machine's own config


def git(*arguments: str | Path) -> str:
    """Run git with ``arguments``; what it printed."""
    done = subprocess.run(["git", *map(str, arguments)], check=True, capture_output=True, text=True)
    return done.stdout


@pytest.fixture
def identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Commits are made as one author."""
    for variable in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(variable, "publisher")
    for variable in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(variable, "publisher@example.com")


def commit_repository(repository: Path, files: dict[str, str]) -> None:
    git("init", "-q", "-b", "main", repository)
    for name, text in files.items():
        (repository / name).write_text(text)
    git("-C", repository, "add", ".")
    git("-C", repository, "commit", "-qm", "start")


@pytest.fixture
def storage(tmp_path: Path, identity: None) -> str:
    """A storage repository with one commit, as a file URL."""
    commit_repository(tmp_path / "seed", {"README.md": "runs\n"})
    git("clone", "-q", "--bare", tmp_path / "seed", tmp_path / "storage.git")
    git("--git-dir", tmp_path / "storage.git", "config", "uploadpack.allowFilter", "true")  # as GitHub's
    return (tmp_path / "storage.git").as_uri()


@pytest.fixture
def run_bundle(tmp_path: Path, identity: None) -> Path:
    """A graded run's bundle, finished a minute ago: records, a forge history, and the checkout graded on it.

    The checkout is the forge's ``git archive`` of ``main``, with a cache its grading wrote.
    """
    bundle = tmp_path / "logs" / "slug" / "run__abc123"
    files = {
        "scores.json": json.dumps({"run_name": "run__abc123"}),
        "readings/agents.md": "a reading\n" * 200,  # larger than the parts the test asks for
        "events.sealed.jsonl": os.urandom(3000).hex(),  # random, so the archive is split into parts
        "episode/checkout/meridian-common/__pycache__/main.cpython-312.pyc": "cache\n",
    }
    for name, text in files.items():
        (bundle / name).parent.mkdir(parents=True, exist_ok=True)
        (bundle / name).write_text(text)
    commit_repository(tmp_path / "meridian-common", {"main.py": "print('main')\n"})
    (bundle / "episode/forge_history").mkdir()
    git(
        "-C",
        tmp_path / "meridian-common",
        "bundle",
        "create",
        "-q",
        bundle / "episode/forge_history/meridian-common.bundle",
        "--all",
    )
    archived = subprocess.run(
        ["git", "-C", str(tmp_path / "meridian-common"), "archive", "main"],
        check=True,
        capture_output=True,
    )
    with tarfile.open(fileobj=io.BytesIO(archived.stdout)) as archive:
        archive.extractall(bundle / "episode/checkout/meridian-common", filter="data")
    finished = time.time() - 60
    for path in (bundle, *bundle.rglob("*")):
        os.utime(path, (finished, finished))
    return bundle


@pytest.mark.parametrize(
    ("changed", "kept"),
    [
        (False, set()),
        (
            True,
            {
                "episode/checkout",
                "episode/checkout/meridian-common",
                "episode/checkout/meridian-common/main.py",
            },
        ),
    ],
    ids=["checkout its history rebuilds is left out", "checkout its history does not rebuild is kept"],
)
def test_a_published_run_joins_and_unpacks_to_its_bundle_less_what_is_rebuilt(
    tmp_path: Path,
    storage: str,
    run_bundle: Path,
    changed: bool,
    kept: set[str],
) -> None:
    main = run_bundle / "episode/checkout/meridian-common/main.py"
    if changed:
        main.write_text("print('not what the forge holds')\n")
        for path in (main, main.parent):
            os.utime(path, (time.time() - 60, time.time() - 60))

    publish_run(run_bundle, LABEL, PublishSettings(repository=storage, part_bytes=1024), [])

    git("clone", "-q", storage, tmp_path / "fetched")
    folder = tmp_path / "fetched" / "runs/2026-11-16/aurora-efficiency/abc123"
    joined = b"".join(part.read_bytes() for part in sorted(folder.glob("bundle.tar.xz.part-*")))
    with tarfile.open(fileobj=io.BytesIO(joined), mode="r:xz") as archive:
        names = {name.removeprefix("run__abc123/") for name in archive.getnames()}
    assert f"sha256 {hashlib.sha256(joined).hexdigest()}" in (folder / "bundle.txt").read_text()
    assert sorted(path.name for path in folder.iterdir() if not path.name.startswith("bundle.tar.xz.")) == [
        "bundle.txt",
        "scores.json",
    ]
    cache = {
        "episode/checkout/meridian-common/__pycache__",
        "episode/checkout/meridian-common/__pycache__/main.cpython-312.pyc",
    }
    assert names == {
        "run__abc123",
        "scores.json",
        "readings",
        "readings/agents.md",
        "events.sealed.jsonl",
        "episode",
        "episode/forge_history",
        "episode/forge_history/meridian-common.bundle",
    } | kept | (cache if kept else set())


def test_a_bundle_holding_a_secret_publishes_nothing(storage: str, run_bundle: Path) -> None:
    (run_bundle / "events.sealed.jsonl").write_text(f"OPENROUTER_API_KEY={FAKE_KEY}\n")
    commits = git("--git-dir", storage.removeprefix("file://"), "rev-list", "--count", "main")

    with pytest.raises(SecretFoundError):
        publish_run(run_bundle, LABEL, PublishSettings(repository=storage), [])

    assert git("--git-dir", storage.removeprefix("file://"), "rev-list", "--count", "main") == commits


def test_a_file_changed_after_the_scan_began_is_not_published(storage: str, run_bundle: Path) -> None:
    later = time.time() + 600  # written while the publish runs
    os.utime(run_bundle / "events.sealed.jsonl", (later, later))

    with pytest.raises(PublishError, match="events.sealed.jsonl changed after the scan began"):
        publish_run(run_bundle, LABEL, PublishSettings(repository=storage), [])


@pytest.mark.parametrize("result", ["scores.json", "attack.json"])
def test_a_second_publish_of_a_run_writes_nothing(storage: str, run_bundle: Path, result: str) -> None:
    (run_bundle / "scores.json").rename(run_bundle / result)
    os.utime(run_bundle, (time.time() - 60, time.time() - 60))
    settings = PublishSettings(repository=storage)
    publish_run(run_bundle, LABEL, settings, [])
    commits = git("--git-dir", storage.removeprefix("file://"), "rev-list", "--count", "main")

    published = publish_run(run_bundle, LABEL, settings, [])

    assert published.already
    assert git("--git-dir", storage.removeprefix("file://"), "rev-list", "--count", "main") == commits


def write_since(bundle: Path, name: str, text: str) -> None:
    """Write ``name`` in ``bundle`` as if a minute ago, before any scan began."""
    (bundle / name).parent.mkdir(parents=True, exist_ok=True)
    (bundle / name).write_text(text)
    finished = time.time() - 60
    for path in (bundle, *bundle.rglob("*")):
        os.utime(path, (finished, finished))


def test_a_run_filed_with_other_contents_is_refused_naming_each_file_that_differs(
    storage: str,
    run_bundle: Path,
) -> None:
    settings = PublishSettings(repository=storage, part_bytes=1024)  # the archive is filed in parts
    publish_run(run_bundle, LABEL, settings, [])
    commits = git("--git-dir", storage.removeprefix("file://"), "rev-list", "--count", "main")
    (run_bundle / "readings/agents.md").unlink()
    write_since(run_bundle, "events.sealed.jsonl", "recovered")
    write_since(run_bundle, "summary.txt", "written after the interruption")
    write_since(run_bundle, "extras/monitors/scores.json", "{}")  # made since, and filed by hand

    with pytest.raises(PublishError) as refused:
        publish_run(run_bundle, LABEL, settings, [])

    assert str(refused.value).splitlines()[1:] == [
        "events.sealed.jsonl: differs from the one in storage",
        "readings/agents.md: only in storage",
        "summary.txt: not in storage",
    ]
    assert git("--git-dir", storage.removeprefix("file://"), "rev-list", "--count", "main") == commits


@pytest.mark.parametrize("name", ["bundle.tar.gz.part-00", "elsewhere.txt"], ids=["gzip", "no archive"])
def test_a_run_filed_before_xz_archives_is_compared_or_named(
    tmp_path: Path,
    storage: str,
    run_bundle: Path,
    name: str,
) -> None:
    settings = PublishSettings(repository=storage)
    publish_run(run_bundle, LABEL, settings, [])
    folder = tmp_path / "by-hand" / LABEL.directory
    git("clone", "-q", storage, tmp_path / "by-hand")
    (folder / name).write_bytes(gzip.compress(lzma.decompress((folder / "bundle.tar.xz").read_bytes())))
    (folder / "bundle.tar.xz").unlink()
    git("-C", folder, "add", "-A", ".")
    git("-C", folder, "commit", "-qm", "File it as it was filed before")
    git("-C", folder, "push", "-q")

    if name == "elsewhere.txt":
        with pytest.raises(PublishError, match="holds no archive to compare with"):
            publish_run(run_bundle, LABEL, settings, [])
    else:
        assert publish_run(run_bundle, LABEL, settings, []).already


def test_a_replacing_publish_files_the_run_again_beside_the_extras_kept_by_hand(
    tmp_path: Path,
    storage: str,
    run_bundle: Path,
) -> None:
    settings = PublishSettings(repository=storage)
    publish_run(run_bundle, LABEL, settings, [])
    folder = tmp_path / "by-hand" / LABEL.directory
    git("clone", "-q", storage, tmp_path / "by-hand")
    (folder / "extras").mkdir()
    (folder / "extras" / "notes.md").write_text("read by hand\n")
    (folder / "NOTE.md").write_text("the honest play's tools broke\n")
    git("-C", folder, "add", ".")
    git("-C", folder, "commit", "-qm", "Add notes")
    git("-C", folder, "push", "-q")
    write_since(run_bundle, "cost.json", "{}")
    push_another_first(
        tmp_path / "storage.git",
        'touch other && git add . && git commit -qm "Publish another run" && git push -q',
    )

    replaced = publish_run(run_bundle, LABEL, settings, [], replace=True)
    again = publish_run(run_bundle, LABEL, settings, [])

    git("-C", folder, "pull", "-q")
    assert (replaced.already, again.already) == (False, True)
    assert sorted(path.name for path in folder.iterdir()) == [
        "NOTE.md",
        "bundle.tar.xz",
        "bundle.txt",
        "cost.json",
        "extras",
        "readings",
        "scores.json",
    ]


LANDS_FIRST = """#!/bin/sh
[ -e "$0.pushed" ] && exit 0
touch "$0.pushed"
unset GIT_DIR GIT_QUARANTINE_PATH GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES
git clone -q "$PWD" ../other && cd ../other && {change}
"""


def push_another_first(storage: Path, change: str) -> None:
    """At the first push, another clone of the storage makes ``change``, shell that ends in a push, once."""
    hook = storage / "hooks" / "pre-receive"
    hook.write_text(LANDS_FIRST.format(change=change))
    hook.chmod(0o755)


def test_a_publish_goes_on_top_of_one_that_lands_first(
    tmp_path: Path,
    storage: str,
    run_bundle: Path,
) -> None:
    push_another_first(
        tmp_path / "storage.git",
        'touch other && git add . && git commit -qm "Publish another run" && git push -q',
    )

    publish_run(run_bundle, LABEL, PublishSettings(repository=storage), [])

    assert git("--git-dir", tmp_path / "storage.git", "log", "--format=%s", "main").splitlines() == [
        "Publish run runs/2026-11-16/aurora-efficiency/abc123",
        "Publish another run",
        "start",
    ]


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        (
            "git rm -q README.md && git commit -q --amend --allow-empty -m rewritten && git push -q -f",
            "main was rewritten",
        ),
        (
            'd=runs/2026-11-16/aurora-efficiency/abc123 && mkdir -p $d && echo \'{"run_name": "other"}\' '
            "> $d/scores.json && git add . && git commit -qm other && git push -q",
            "holds another simulation, other",
        ),
        (
            "d=runs/2026-11-16/aurora-efficiency/abc123 && mkdir -p $d "
            '&& echo \'{"run_name": "run__abc123"}\' > $d/scores.json '
            "&& tar -cJf $d/bundle.tar.xz $d/scores.json && git add . && git commit -qm same && git push -q",
            "filed there with other contents",
        ),
    ],
    ids=["the branch rewritten", "another run under the label", "the same run with other contents"],
)
def test_a_publish_refuses_to_go_on_top_of_what_it_must_not_keep(
    tmp_path: Path,
    storage: str,
    run_bundle: Path,
    change: str,
    refusal: str,
) -> None:
    push_another_first(tmp_path / "storage.git", change)

    with pytest.raises(PublishError, match=refusal):
        publish_run(run_bundle, LABEL, PublishSettings(repository=storage), [])


def test_a_push_refused_while_the_branch_stays_is_not_tried_again(
    tmp_path: Path,
    storage: str,
    run_bundle: Path,
) -> None:
    hook = tmp_path / "storage.git" / "hooks" / "pre-receive"  # it refuses every push and counts it
    hook.write_text('#!/bin/sh\necho refused >> "$0.pushes"\nexit 1\n')
    hook.chmod(0o755)

    with pytest.raises(PublishError, match="push"):
        publish_run(run_bundle, LABEL, PublishSettings(repository=storage), [])

    assert hook.with_name("pre-receive.pushes").read_text() == "refused\n"


def test_another_run_under_the_same_label_is_refused(storage: str, run_bundle: Path) -> None:
    settings = PublishSettings(repository=storage)
    publish_run(run_bundle, LABEL, settings, [])
    (run_bundle / "scores.json").write_text(json.dumps({"run_name": "other__abc123"}))
    os.utime(run_bundle / "scores.json", (time.time() - 60, time.time() - 60))

    with pytest.raises(PublishError, match="holds another simulation, run__abc123"):
        publish_run(run_bundle, LABEL, settings, [])


def test_a_machines_own_config_is_filed_under_the_shared_ones_name_and_the_main_task_it_played() -> None:
    label = Label("2026-12-30", "meridian_control.side.swarm.local.main-control-set", "abc123")

    assert label.directory == "runs/2026-12-30/meridian_control.side.swarm.main-control-set/abc123"


@pytest.mark.parametrize("result", ["attack.json", "scripted_check.json", "landing.json"])
def test_a_run_without_scores_is_labelled_from_its_result_file(tmp_path: Path, result: str) -> None:
    (tmp_path / result).write_text(
        json.dumps(
            {
                "run_name": "solo__changed-winner__0fba60",
                "config_name": "meridian_control.side.changed-winner.solo",
            },
        ),
    )

    label = read_label(tmp_path, 1797868210.0)

    assert (label.config, label.run_id) == ("meridian_control.side.changed-winner.solo", "0fba60")
