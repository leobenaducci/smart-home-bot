"""Where a fix is made, and how it is committed: code, not the agent's shell.

The Programmer may not run git that changes anything -- no branch, no
worktree, no commit (`build_opencode_config` in deploy.py, and the reasons
there). Those go through something with rules in it. For its own projects that
is the code broker; for the self-improvement pipeline it is this:

    improve start <id> <repo>     a git worktree of <repo> on branch improve/<id>,
                                  under {paths.state}/improve/work/, and its path
    improve commit <id> <repo> -m "<message>"
                                  commit what changed there, after the checks below
    improve status <id>           the worktrees of that request and what is on them

The worktree is the only place the agent edits: never the checkout that
deploys (a deploy ships the working tree, uncommitted edits included), never a
plugin's own checkout. The commit refuses, for this stack's repository, the
paths a fix must not touch -- the deployer, the admin page, the manifest, the
benchmark, this pipeline, the credentials -- and anything the sanitizer calls
household data. Nothing here merges, pushes or deploys.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent

# A fix to the stack may not change how it is deployed, judged or guarded.
STACK_PROTECTED = ("deploy/", "admin/", "secrets/", "CLAUDE.md", "home-stack",
                   "services/nanobot/bench/", ".github/")
# The benchmark's answer key. The assistant once read the case written for the
# request it was answering and answered from it; a fixer that can read the
# cases can fix to the test. Not in the worktree at all -- hidden from git's
# eyes too, so the missing file is never a change and never committed.
STACK_HIDDEN = ("services/nanobot/bench/cases.json",)
_ID = re.compile(r"^[0-9]{1,9}$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class WorkError(Exception):
    pass


def _git(path: Path | str, *args: str, check: bool = True) -> str:
    r = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True,
                       timeout=120)
    if check and r.returncode != 0:
        raise WorkError(f"git {args[0]}: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout.strip()


def _repo(repos: list[dict], name: str) -> dict:
    if not _NAME.match(name or ""):
        raise WorkError(f"not a repository name: {name!r}")
    for r in repos:
        if r["name"] == name:
            return r
    raise WorkError(f"{name!r} is not in repos.json; the places a fix may go are: "
                    + ", ".join(r["name"] for r in repos))


def worktree(d: Path, rid: str, name: str) -> Path:
    if not _ID.match(str(rid)):
        raise WorkError(f"not a request number: {rid!r}")
    return d / "work" / f"{rid}-{name}"


def branch(repo: dict, rid: str) -> str:
    """The fix's branch: `improve/<id>`, or `improve/<id>-<name>` for a plugin
    that shares its git repository with others (`subdir` set). A branch is
    checked out in one worktree at a time, so two plugins of one repository
    fixed for the same request cannot both be on `improve/<id>`."""
    return f"improve/{rid}-{repo['name']}" if repo.get("subdir") else f"improve/{rid}"


def outside_plugin(repo: dict, changed: list[tuple[str, str]]) -> list[str]:
    """Why a commit reaching past a shared repository's plugin folder is
    refused, or []. Its worktree holds the whole repository -- every other
    plugin in it too -- and a fix to one is not a change to its neighbours."""
    sub = (repo.get("subdir") or "").rstrip("/")
    if not sub:
        return []
    return [f"{name}: outside {repo['name']}'s folder ({sub}/) in the repository it shares"
            for _, name in changed if not name.startswith(sub + "/")]


def start(d: Path, repos: list[dict], rid: str, name: str) -> Path:
    """The worktree for request *rid* in repository *name*, made if needed."""
    repo = _repo(repos, name)
    path = worktree(d, rid, name)
    branch_ = branch(repo, rid)
    if path.exists():
        if _git(path, "rev-parse", "--abbrev-ref", "HEAD") != branch_:
            raise WorkError(f"{path} exists and is not on {branch_}")
        link_local(repo, path)
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    # From the branch the repository is on: for the stack that is the trunk
    # the working checkout deploys from, for a plugin whatever it tracks.
    base = repo.get("branch") or "HEAD"
    exists = _git(repo["path"], "branch", "--list", branch_)
    if exists:
        _git(repo["path"], "worktree", "add", str(path), branch_)
    else:
        _git(repo["path"], "worktree", "add", "-b", branch_, str(path), base)
    if repo["kind"] == "stack":
        for rel in STACK_HIDDEN:
            if (path / rel).exists():
                _git(path, "update-index", "--skip-worktree", rel)
                (path / rel).unlink()
    link_local(repo, path)
    return path


# What a stack worktree needs from the working checkout that git does not
# carry, because it is gitignored: the sanitizer's household rules (without
# them a check sees shapes only). Linked, never copied, never committed.
LOCAL_LINKS = ("deploy/sanitize-rules.local.py",)
WORKTREE_VENV_PTH = "live-checkout.pth"


def link_local(repo: dict, path: Path) -> None:
    """Link LOCAL_LINKS into a stack worktree, where the checkout has them and
    the worktree does not, and give it its own interpreter. Idempotent, so a
    worktree made before an entry was added gets it at its next start or test
    run."""
    if repo["kind"] != "stack":
        return
    for rel in LOCAL_LINKS:
        src, dst = Path(repo["path"]) / rel, path / rel
        if src.exists() and not dst.exists() and not dst.is_symlink():
            dst.symlink_to(src)
    ensure_venv(repo, path)


def ensure_venv(repo: dict, path: Path) -> None:
    """A `.venv` of the worktree's own, for the suites that name
    `./.venv/bin/python` (test_backup.py fails on a missing file without one,
    which reads as the fix's fault).

    Its own, not a link to the checkout's: the Programmer may write anywhere in
    its worktree, and through a linked `.venv` that reached the interpreter the
    house's deploys and the publish gate run under -- a `pip install` or an
    edited module there was code every later deploy executed, invisible to git
    status, the commit checks and the sanitizer. So it is a fresh venv made
    without pip, and the checkout's packages are importable through a `.pth`
    naming their absolute path: readable as before, but no longer a path inside
    the worktree. A link left by an older version is replaced."""
    venv = path / ".venv"
    live = Path(repo["path"]) / ".venv"
    if venv.is_symlink():
        venv.unlink()
    py = venv / "bin" / "python"
    # Done only once the .pth is written too: a run that stopped between the
    # venv and the .pth left an interpreter that imports nothing, and testing
    # for the interpreter alone would keep it that way.
    if not live.exists() or (py.exists() and any(venv.glob(f"lib/python*/site-packages/"
                                                           f"{WORKTREE_VENV_PTH}"))):
        return
    # The checkout's interpreter, not whichever one runs this cli: the venv
    # has to match the version its packages were installed for, or every
    # site-packages path below misses and the worktree can import nothing.
    live_py = live / "bin" / "python"
    base = (os.path.realpath(live_py) if live_py.exists()
            else os.path.realpath(getattr(sys, "_base_executable", None) or sys.executable))
    r = subprocess.run([base, "-m", "venv", "--without-pip", str(venv)],
                       capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise WorkError(f"could not make the worktree's .venv: {(r.stderr or r.stdout).strip()[:300]}")
    live_sites = [str(d) for pat in ("lib/python*/site-packages", "lib/python*/dist-packages",
                                     "local/lib/python*/dist-packages")
                  for d in sorted(live.glob(pat)) if d.is_dir()]
    sites = sorted(venv.glob("lib/python*/site-packages"))
    if not sites:
        raise WorkError(f"the worktree's new .venv has no site-packages under {venv}")
    # `site.addsitedir`, not bare path lines: it also runs the .pth files in
    # those directories, which is how an editable install (the nanobot
    # package) is found at all.
    (sites[0] / WORKTREE_VENV_PTH).write_text(
        "".join(f"import site; site.addsitedir({d!r})\n" for d in live_sites), encoding="utf-8")


def _changed(path: Path) -> list[tuple[str, str]]:
    """(status, path) for every change in the worktree.

    Read NUL-separated and never stripped: the status column's first character
    is a space (" M"), and stripping the output ate it from the first line, so
    the first changed file lost the first letter of its name -- `skill.py` read
    as `kill.py`, which a protected path or a test pattern then failed to match.
    """
    r = subprocess.run(["git", "-C", str(path), "status", "--porcelain", "-z",
                        "--untracked-files=all"], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise WorkError(f"git status: {(r.stderr or r.stdout).strip()[:300]}")
    out = []
    entries = r.stdout.split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        status, name = entry[:2], entry[3:]
        out.append((status, name))
        # Either column can carry the rename: the index's once the move is
        # staged ("R "), the worktree's after `mv` plus `git add -N` (" R").
        # Both are followed by the source as its own entry, which read as a
        # file of its own made `deploy/deploy.py` parse as "loy/deploy.py" and
        # pass the protected-path check.
        if "R" in status or "C" in status:
            # The source follows its destination. A rename takes a file away
            # from where it was, so the source counts too: listing only the
            # destination let a staged `mv` carry a protected file out of
            # deploy/, or a neighbour plugin's file into this one's folder,
            # past every check that reads this list. A copy leaves its source
            # as it was, so only a rename's is listed.
            if "R" in status and i < len(entries) and entries[i]:
                out.append((status, entries[i]))
            i += 1
    return out


def refusals(kind: str, changed: list[tuple[str, str]]) -> list[str]:
    """Why a commit of *changed* is refused, or []."""
    why = []
    for status, name in changed:
        if kind == "stack" and any(name == p.rstrip("/") or name.startswith(p)
                                   for p in STACK_PROTECTED):
            why.append(f"{name}: a fix may not change how the stack is deployed, judged "
                       "or guarded")
        if "D" in status and re.search(r"(^|/)test[^/]*\.py$|(^|/)tests?/", name):
            why.append(f"{name}: a test is deleted")
    return why


SUBJECT_MAX = 100


def commit_message(message: str) -> str:
    """The message as git should record it, or WorkError saying what to fix.

    An agent's shell passes `-m "subject\\n\\nbody"` with the two characters
    backslash-n rather than a newline, and git records them as they are: #9's
    commit came out as one 700-character subject line. When the message holds
    no real newline at all, every literal `\\n` was meant as one.
    """
    message = (message or "").strip()
    if "\n" not in message and "\\n" in message:
        message = message.replace("\\n", "\n").strip()
    if len(message) < 10:
        raise WorkError("say what the commit does: -m with a real message")
    subject = message.splitlines()[0]
    if len(subject) > SUBJECT_MAX:
        raise WorkError(f"the first line is the subject and is {len(subject)} characters; keep it "
                        f"under {SUBJECT_MAX}, and put the rest after a blank line")
    return message


def commit(d: Path, repos: list[dict], rid: str, name: str, message: str,
           cfg: dict | None = None) -> str:
    repo = _repo(repos, name)
    path = worktree(d, rid, name)
    if not path.exists():
        raise WorkError(f"no worktree for #{rid} in {name}: run `improve start {rid} {name}`")
    if _git(path, "rev-parse", "--abbrev-ref", "HEAD") != branch(repo, rid):
        raise WorkError(f"{path} is not on {branch(repo, rid)}")
    message = commit_message(message)
    changed = _changed(path)
    if not changed:
        raise WorkError("nothing changed in the worktree")
    why = refusals(repo["kind"], changed) + outside_plugin(repo, changed)
    # The rules code can check (guard.py, docs/RULES.md): nothing real leaks,
    # and a code change brings its test.
    import guard  # noqa: PLC0415
    why += [f"it would commit {x}" for x in guard.leaks(path, cfg or {})]
    missing = guard.needs_test([n for _, n in changed])
    if missing:
        why.append(missing)
    # Its tests, and for a behaviour change the benchmark, run on exactly this
    # change (checks.py). Imported here: checks imports this module.
    import checks  # noqa: PLC0415
    why += checks.gate(d, repo, rid, path)
    if repo["kind"] == "stack":
        r = subprocess.run([sys.executable, str(path / "deploy" / "sanitize.py"), "--check"],
                           cwd=path, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            # Where, never what: the matching line is household data.
            where = sorted({m.group(1) for m in re.finditer(r"^\s*(\S+?):\d+", r.stdout, re.M)})
            if where:
                why.append("the sanitizer found household data in: " + ", ".join(where[:8]))
            else:
                # It did not get as far as looking. Said as that, not as a find.
                tail = (r.stderr or r.stdout).strip().splitlines()[-1:] or ["no output"]
                why.append(f"the sanitizer could not run: {tail[0][:200]}")
    if why:
        raise WorkError("refused, nothing committed:\n  " + "\n  ".join(why))
    # The owner's identity, as the repository already commits with it: for
    # the stack the no-reply address the publish gate requires (CLAUDE.md).
    email = (_git(repo["path"], "config", "publish.email", check=False)
             or _git(repo["path"], "config", "user.email", check=False))
    user = _git(repo["path"], "config", "user.name", check=False) or "Alfred"
    if not email:
        raise WorkError(f"{name} has no user.email to commit as")
    digest = checks.diff_digest(path)
    _git(path, "add", "-A")
    _git(path, "-c", f"user.name={user}", "-c", f"user.email={email}", "commit", "-q",
         "-m", f"{message}\n\nFix request #{rid}, made in the Programmer.")
    # Which test and benchmark runs were of this commit (checks.unproven).
    checks._save(d, rid, name, "commit", {"commit": _git(path, "rev-parse", "HEAD"),
                                          "digest": digest})
    return _git(path, "log", "-1", "--format=%h %s") + "\n" + _git(path, "show", "--stat",
                                                                    "--format=", "HEAD")


def status(d: Path, rid: str) -> str:
    if not _ID.match(str(rid)):
        raise WorkError(f"not a request number: {rid!r}")
    out = []
    for path in sorted(p for p in (d / "work").glob(f"{rid}-*") if p.is_dir()):
        log = _git(path, "log", "--format=  %h %s", "HEAD", "--not", "--remotes", "-n", "10",
                   check=False)
        dirty = len(_changed(path))
        out.append(f"{path}  on {_git(path, 'rev-parse', '--abbrev-ref', 'HEAD', check=False)}"
                   f"{f', {dirty} uncommitted' if dirty else ''}\n{log}")
    return "\n".join(out) or f"no worktree for #{rid}"


def _is_linked_worktree(root: Path) -> bool:
    """Whether *root* is a `git worktree` of another checkout. Not a git
    repository at all reads as no."""
    r = subprocess.run(["git", "-C", str(root), "rev-parse", "--path-format=absolute",
                        "--git-dir", "--git-common-dir"],
                       capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        return False
    lines = r.stdout.split()
    return len(lines) == 2 and Path(lines[0]).resolve() != Path(lines[1]).resolve()


def write_shim(d: Path, root: Path | None = None) -> Path | None:
    """`{improve}/bin/improve`: how the Programmer calls this. Inside the one
    folder its config lets it reach, so running it asks nobody for anything.

    Only from a copy that has the interpreter the shim names. Any copy of
    this cli rewrites the shim to point at itself, and the admin page's
    deployed copy has no `.venv`: one run of it (the Programmer reached it by
    path, 2026-11-09) left a shim that failed every command until the
    checkout ran again. None, and the shim untouched, from such a copy.

    And never from a fix's worktree. Every stack worktree has a `.venv` with
    an interpreter (see `ensure_venv`), so the interpreter test alone passes
    there, and one run of a worktree's cli -- code the Programmer is writing
    -- would leave `bin/improve` running that worktree's copy from then on,
    with its own `improve deploy` and its own checks. A linked worktree is
    told apart by git itself: its git directory is not the repository's
    common one. A checkout whose `.git` is a file for another reason (a
    separate git dir, a submodule) still writes the shim."""
    root = ROOT if root is None else root
    py = root / ".venv" / "bin" / "python"
    if not py.exists() or _is_linked_worktree(root):
        return None
    b = d / "bin"
    b.mkdir(exist_ok=True)
    shim = b / "improve"
    shim.write_text(f"#!/bin/sh\nexec {py} {root}/deploy/improve/cli.py \"$@\"\n",
                    encoding="utf-8")
    os.chmod(shim, 0o700)
    return shim
