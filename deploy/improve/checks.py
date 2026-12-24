"""What a fix has to pass before it may be committed: its tests, and -- for a
change to how the assistant behaves -- the benchmark, before and after.

    improve test <id> <repo>      the test suites of what the worktree changed
    improve bench <id> <repo>     the benchmark's roles on the current code and on the
                                  worktree's, in the member's own assistant container

The commit refuses a change whose tests fail, and a change to the assistant's
behaviour -- its skills, its agent code, its prompts -- with no benchmark run
for exactly that diff, one that did not really run, or one where a role got
worse. That is the part a
model cannot talk its way past: on 2026-09-29 the Programmer proposed a
runner change that would have broken every skill call, and later edited the
record of a measurement to fit its plan. Tests and the benchmark do not read
the plan's reasoning; they run the code.

The benchmark's cases come from this checkout, never the worktree -- they are
the answer key, kept out of the fixer's reach -- and only role totals and the
ids of failing cases come back, never a case's prompt or its checks.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path

import work as W

ROOT = W.ROOT
PY = str(ROOT / ".venv" / "bin" / "python")
# What in this stack changes how the assistant behaves, and so needs the
# benchmark as well as the tests.
BEHAVIOUR = ("services/nanobot/nanobot/", "services/nanobot/config/")
# Shipped in the same package and never loaded by a turn of the benchmark: how
# messages arrive and leave, the code broker (a container of its own), the web
# pages and the updater. A benchmark of a change to these measures the models'
# noise -- #74 changed the WhatsApp bridge and waited 45 minutes for one. A
# list of what is out, so a file nobody thought of is still measured;
# test_improve.py fails if the assistant's loop loads one of these.
NOT_BENCHED = ("services/nanobot/nanobot/code_broker/", "services/nanobot/nanobot/webui/",
               "services/nanobot/nanobot/web/", "services/nanobot/nanobot/channels/",
               "services/nanobot/nanobot/update", "services/nanobot/nanobot/release",
               "services/nanobot/nanobot/household/whatsapp_bridge.py",
               "services/nanobot/nanobot/household/mqtt_channel.py",
               "services/nanobot/nanobot/household/channel_overrides.py")
# The one module in there the loop does load: where a notification goes.
BENCHED_ANYWAY = ("services/nanobot/nanobot/channels/notification_routes.py",)
# The benchmark's roles for a behaviour change, unless asked for others: the
# everyday turns and the tool calls are where a skill or runner change shows.
DEFAULT_ROLES = "everyday,tools"
# A role may lose this many cases between runs and still count as unchanged:
# the models sample, and the same case passes and fails from run to run.
NOISE = 1


def changed_files(path: Path, branch: str = "") -> list[str]:
    """Files the worktree changes against the branch it started from, committed
    or not."""
    base = W._git(path, "merge-base", "HEAD", branch, check=False) if branch else ""
    committed = []
    if base:
        committed = W._git(path, "diff", "--name-only", base, "HEAD", check=False).splitlines()
    return sorted(set(committed) | {name for _, name in W._changed(path)})


def diff_digest(path: Path) -> str:
    """What exactly is being judged: the worktree's uncommitted diff plus its
    untracked files, hashed. A benchmark run is for this digest and no other."""
    h = hashlib.sha256()
    h.update(W._git(path, "diff", "HEAD", check=False).encode())
    for status, name in W._changed(path):
        if status.strip() == "??" and (path / name).is_file():
            h.update(name.encode())
            h.update((path / name).read_bytes())
    return h.hexdigest()[:16]


def _suites(kind: str, path: Path, files: list[str],
            root: Path | None = None) -> list[tuple[str, list[str], Path]]:
    """(label, argv, cwd) for the test suites *files* call for. *root* is a
    plugin's own folder, when it shares its repository (the worktree holds the
    whole repository, and plugin.yml is in the plugin's folder)."""
    root = root or path
    out: list[tuple[str, list[str], Path]] = []
    if kind == "stack":
        if any(f.startswith("services/nanobot/") for f in files):
            # The household's own suite, plus every test file the change itself
            # touches -- not upstream's whole tree. On the interpreter this runs
            # with, upstream's suite is red before any change (2026-11-30: 47
            # failed and 93 errors on an untouched checkout, most of them
            # environment-sensitive update and CLI tests), and with -x the
            # first of those refused every nanobot fix whatever it changed. The
            # household code is what a fix here touches; a fix that edits an
            # upstream file brings, or edits, the test that shows it.
            nb = path / "services" / "nanobot"
            own = [f[len("services/nanobot/"):] for f in files
                   if f.startswith("services/nanobot/tests/") and f.endswith(".py")
                   and not f.startswith("services/nanobot/tests/household/")
                   and Path(f).name.startswith("test_") and (path / f).is_file()]
            out.append(("nanobot", [PY, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
                                    "tests/household", *own], nb))
        if any(f.startswith("services/home-core/") for f in files):
            for t in sorted((path / "services" / "home-core" / "local").glob("test_*.py")):
                out.append((f"home-core {t.name}", [PY, t.name], t.parent))
        if any(f.startswith(("deploy/", "config/")) for f in files):
            for t in sorted((path / "deploy").glob("test_*.py")):
                out.append((f"deploy {t.name}", [PY, str(t)], path))
        if any(f.startswith("admin/") for f in files):
            for t in sorted((path / "admin").glob("test_*.py")):
                out.append((f"admin {t.name}", [PY, str(t)], path))
        if any(f.startswith("i18n/") for f in files):
            out.append(("i18n", [PY, "i18n/check.py"], path))
        return out
    # A plugin says how it is tested (`tests:` in plugin.yml, a command run from
    # its root); otherwise the test scripts beside what changed.
    try:
        import yaml  # noqa: PLC0415
        doc = yaml.safe_load((root / "plugin.yml").read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        doc = {}
    if isinstance(doc.get("tests"), str) and doc["tests"].strip():
        return [("plugin tests", ["sh", "-c", doc["tests"]], root)]
    dirs = sorted({(path / f).parent for f in files})
    for d in dirs:
        for t in sorted(d.glob("test_*.py")):
            out.append((f"{t.relative_to(path)}", [PY, t.name], d))
    return out


def run_tests(d: Path, repos: list[dict], rid: str, name: str, run=subprocess.run) -> dict:
    repo = W._repo(repos, name)
    path = W.worktree(d, rid, name)
    if not path.exists():
        raise W.WorkError(f"no worktree for #{rid} in {name}")
    W.link_local(repo, path)
    files = changed_files(path, repo.get("branch") or "")
    suites = _suites(repo["kind"], path, files,
                     path / repo["subdir"] if repo.get("subdir") else path)
    results = []
    for label, argv, cwd in suites:
        # A scratch state (suites default to the live one, and one has deleted
        # real accounts), and the worktree's own package first on the path.
        env = dict(os.environ, HOME_STACK_STATE_DIR=tempfile.mkdtemp(prefix="improve-test-"),
                   PYTHONPATH=str(path / "services" / "nanobot"))
        t0 = time.time()
        r = run(argv, cwd=str(cwd), capture_output=True, text=True, timeout=1800, env=env)
        tail = [ln for ln in (r.stdout or "").splitlines() + (r.stderr or "").splitlines()
                if ln.strip()][-3:]
        results.append({"suite": label, "ok": r.returncode == 0,
                        "seconds": round(time.time() - t0), "tail": tail})
    record = {"digest": diff_digest(path), "head": W._git(path, "rev-parse", "HEAD"),
              "files": files, "suites": results,
              "ok": all(x["ok"] for x in results), "at": int(time.time())}
    _save(d, rid, name, "tests", record)
    return record


def touches_behaviour(kind: str, files: list[str]) -> bool:
    """Whether the benchmark can say anything about the change."""
    return kind == "stack" and any(
        f.startswith(BEHAVIOUR) and (not f.startswith(NOT_BENCHED) or f in BENCHED_ANYWAY)
        for f in files)


def _record_path(d: Path, rid: str, name: str, what: str) -> Path:
    return d / "work" / f"{rid}-{name}.{what}.json"


def _save(d: Path, rid: str, name: str, what: str, record: dict) -> None:
    p = _record_path(d, rid, name, what)
    p.write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def _load(d: Path, rid: str, name: str, what: str) -> dict | None:
    try:
        return json.loads(_record_path(d, rid, name, what).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# A failure that is the run's, not the answer's: the call, the clock, a crash.
# Its words come back; those of a wrong answer do not, being the answer key's.
_NO_ANSWER = re.compile(r"the model call failed: |timed out after |\w*(?:Error|Exception|Timeout)\w*: ")


def _answers(cases: list[dict]) -> dict:
    """How many cases got an answer that could be judged, and what most of the
    others said instead."""
    said = Counter()
    answered = 0
    for c in cases:
        broke = next((str(f) for f in c.get("failures") or [] if _NO_ANSWER.match(str(f))), "")
        if c.get("passed") or (str(c.get("reply") or c.get("calls") or "").strip() and not broke):
            answered += 1
        else:
            said[" ".join(broke.split())[:200] or "an empty answer"] += 1
    return {"answered": answered, "why": said.most_common(1)[0][0] if said else ""}


def _bench_once(container: str, model: str, roles: str, pkg: str | None, run) -> dict:
    """One benchmark run in *container*, on its own code or -- with *pkg* -- on
    the nanobot package copied in there. Returns the run's summary."""
    run_id = f"improve-{os.getpid()}-{int(time.time() * 1000)}"
    work = f"/tmp/{run_id}-bench"
    # The cases and the benchmark from this checkout: the answer key never
    # comes from the worktree, and the benchmark deletes its copy once read.
    run(["docker", "cp", str(ROOT / "services" / "nanobot" / "bench") + "/.",
         f"{container}:{work}"], capture_output=True, text=True, timeout=120, check=True)
    out = f"/tmp/{run_id}.json"
    argv = ["docker", "exec"]
    if pkg:
        argv += ["-e", f"PYTHONPATH={pkg}"]
    argv += [container, "python3", f"{work}/model_bench.py", "--model", model,
             "--roles", roles, "--out", out]
    r = run(argv, capture_output=True, text=True, timeout=3600)
    if r.returncode != 0:
        raise W.WorkError(f"the benchmark failed: {(r.stderr or r.stdout).strip()[-300:]}")
    got = run(["docker", "exec", container, "cat", out], capture_output=True, text=True,
              timeout=60)
    run(["docker", "exec", container, "rm", "-rf", work, out], capture_output=True, timeout=60)
    doc = json.loads(got.stdout)
    failing = sorted({c.get("id", "?") for c in doc.get("cases") or [] if not c.get("passed")})
    return {"summary": doc.get("summary") or {}, "failing": failing,
            **_answers(doc.get("cases") or [])}


def run_bench(d: Path, repos: list[dict], rid: str, name: str, container: str, model: str,
              roles: str = DEFAULT_ROLES, repeat: int = 1, run=subprocess.run,
              busy=None) -> dict:
    """The benchmark's *roles*, *repeat* times, on the running code and on the
    worktree's. Only this stack's assistant has a benchmark."""
    repo = W._repo(repos, name)
    if repo["kind"] != "stack":
        raise W.WorkError(f"{name} has no benchmark; its tests are what judge it")
    path = W.worktree(d, rid, name)
    if not path.exists():
        raise W.WorkError(f"no worktree for #{rid} in {name}")
    if not touches_behaviour(repo["kind"], changed_files(path, repo.get("branch") or "")):
        raise W.WorkError("this change needs no benchmark: none of it is code the benchmark runs, "
                          "so a score would say nothing about it. Its tests are what judge it")
    if busy and busy():
        raise W.WorkError("a benchmark or a deploy is running; try again when it has finished")
    if not re.fullmatch(r"[a-z0-9,]+", roles):
        raise W.WorkError(f"not a list of roles: {roles!r}")
    digest, head = diff_digest(path), W._git(path, "rev-parse", "HEAD")
    # The worktree's package, copied in beside the benchmark: the container's
    # own is left alone, and PYTHONPATH puts this one first for this run only.
    pkg_dir = f"/tmp/improve-{rid}-{digest}"
    run(["docker", "exec", container, "rm", "-rf", pkg_dir], capture_output=True, timeout=60)
    run(["docker", "exec", container, "mkdir", "-p", pkg_dir], capture_output=True, timeout=60)
    run(["docker", "cp", str(path / "services" / "nanobot" / "nanobot"), f"{container}:{pkg_dir}/"],
        capture_output=True, text=True, timeout=300, check=True)
    runs = {"before": [], "after": []}
    try:
        for _ in range(max(1, repeat)):
            runs["before"].append(_bench_once(container, model, roles, None, run))
            if not compare({side: runs["before"] for side in runs}, roles)["ran"]:
                break                       # nothing to compare the other half with
            runs["after"].append(_bench_once(container, model, roles, pkg_dir, run))
    finally:
        run(["docker", "exec", container, "rm", "-rf", pkg_dir], capture_output=True, timeout=60)
    verdict = compare(runs, roles)
    record = {"digest": digest, "head": head, "roles": roles, "repeat": repeat, "model": model,
              "container": container, "runs": runs, **verdict, "at": int(time.time())}
    _save(d, rid, name, "bench", record)
    return record


def compare(runs: dict, roles: str) -> dict:
    """Per role, the best of each side's runs, and whether *after* fell more
    than the noise below *before*. A run nobody answered, or a role that scored
    nothing to begin with, is not a comparison: `ran` is False, `why` says
    what happened, and it does not pass. 0 of 13 before and 0 after read as "no
    role got worse" until 2026-12-24 (#74)."""
    table, worse, why = {}, [], []
    for side in ("before", "after"):
        for r in runs[side]:
            if r.get("answered") == 0:
                why.append(f"no case got an answer {side} the change"
                           + (f" ({r['why']})" if r.get("why") else ""))
    for role in roles.split(","):
        b = [r["summary"].get(role, {}).get("passed", 0) for r in runs["before"]]
        a = [r["summary"].get(role, {}).get("passed", 0) for r in runs["after"]]
        total = max([r["summary"].get(role, {}).get("total", 0)
                     for r in runs["before"] + runs["after"]] or [0])
        table[role] = {"before": max(b or [0]), "after": max(a or [0]), "total": total}
        if not total:
            why.append(f"no {role} case ran")
        elif not table[role]["before"]:
            why.append(f"{role} scored 0 of {total} before the change")
        elif a and max(a) < max(b) - NOISE:
            worse.append(role)
    if runs["before"] and not runs["after"] and not why:
        why = ["not finished"]
    return {"table": table, "worse": worse, "ran": not why, "why": "; ".join(dict.fromkeys(why)),
            "ok": not why and not worse}


def bench_verdict(rec: dict) -> dict:
    """What a recorded run says, by the rules as they are now."""
    return compare(rec["runs"], rec["roles"]) if rec.get("runs") else {
        "ran": False, "why": "the record holds no runs", "worse": [], "table": {}, "ok": False}


# The digest of a worktree with nothing uncommitted: what is run is the commit.
CLEAN = hashlib.sha256(b"").hexdigest()[:16]


def unproven(d: Path, repo: dict, rid: str, commit: str, files: list[str]) -> list[str]:
    """Which checks *commit* -- the exact one -- has not passed, or []: run on
    the change it was made from, or on the commit itself (after a rebase)."""
    name = repo["name"]
    made = _load(d, rid, name, "commit") or {}

    def ran_on(rec: dict | None) -> bool:
        return bool(rec) and ((rec.get("head") == commit and rec.get("digest") == CLEAN)
                              or (made.get("commit") == commit and rec.get("digest") == made.get("digest")))
    why = []
    tests = _load(d, rid, name, "tests")
    if not ran_on(tests):
        why.append(f"there is no test run of this commit: improve test {rid} {name}")
    elif not tests.get("ok"):
        why.append("its tests fail")
    elif not tests.get("suites") and any(f.endswith((".py", ".js", ".html", ".sh", ".php")) for f in files):
        why.append("no test suite covers what it changes")
    if touches_behaviour(repo["kind"], files):
        bench = _load(d, rid, name, "bench")
        if not ran_on(bench):
            why.append(f"there is no benchmark run of this commit: improve bench {rid} {name}")
        elif not (said := bench_verdict(bench))["ran"]:
            why.append(f"its benchmark did not run: {said['why']}")
        elif not said["ok"]:
            why.append("its benchmark got worse")
    return why


def gate(d: Path, repo: dict, rid: str, path: Path) -> list[str]:
    """Why a commit of the worktree as it stands is refused, or []."""
    why = []
    digest = diff_digest(path)
    files = changed_files(path, repo.get("branch") or "")
    tests = _load(d, rid, repo["name"], "tests")
    if not tests or tests.get("digest") != digest:
        why.append(f"no test run for this exact change: improve test {rid} {repo['name']}")
    elif not tests.get("ok"):
        bad = ", ".join(s["suite"] for s in tests["suites"] if not s["ok"])
        why.append(f"tests fail: {bad}")
    if touches_behaviour(repo["kind"], files):
        bench = _load(d, rid, repo["name"], "bench")
        if not bench or bench.get("digest") != digest:
            why.append(f"it changes how the assistant behaves, and there is no benchmark run "
                       f"for this exact change: improve bench {rid} {repo['name']}")
        elif not (said := bench_verdict(bench))["ran"]:
            why.append(f"the benchmark did not run: {said['why']}")
        elif not said["ok"]:
            why.append("the benchmark got worse: " + ", ".join(
                f"{r} {said['table'][r]['before']}->{said['table'][r]['after']}"
                f"/{said['table'][r]['total']}" for r in said["worse"]))
    return why
