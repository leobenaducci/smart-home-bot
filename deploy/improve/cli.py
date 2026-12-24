"""./home-stack improve -- the self-improvement pipeline's house side.

    ./home-stack improve collect                 yesterday's episodes, redacted, into the inbox
    ./home-stack improve collect --day 2026-09-29
    ./home-stack improve collect --days 7        the last seven days
    ./home-stack improve collect --no-model      without the local model's name pass
    ./home-stack improve inbox                   what the inbox holds, by signal
    ./home-stack improve review                  yesterday, written up on the local model (2am timer)
    ./home-stack improve review --no-model       the same, code only
    ./home-stack improve repos                   where a fix may be made: this stack and its plugins
    ./home-stack improve start <id> <repo>       a worktree on improve/<id> for request <id>
    ./home-stack improve commit <id> <repo> -m   commit the fix there, after the checks
    ./home-stack improve list [--login L]        fix requests, their worktrees, committed or published
    ./home-stack improve close <id>... --as fixed|obsolete|duplicate|wontfix -m WHY
    ./home-stack improve group [--apply]         the open nightly requests with one cause, as one
    ./home-stack improve status <id>             the request's worktrees and commits
    ./home-stack improve publish <id> <repo>     fast-forward the repository to the fix (and push a plugin's)
    ./home-stack improve deploy <id> <repo>      deploy what the published fix changed

The Programmer calls the last three as `{paths.state}/improve/bin/improve`.

Nothing here calls a model outside the house. The inbox it writes is what the
evaluator reads (docs/self-improvement.md); the raw history never is.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import collect as C  # noqa: E402
import redact as R  # noqa: E402
import repos as RP  # noqa: E402
import work as W  # noqa: E402
import ship as S  # noqa: E402
import checks as K  # noqa: E402
import measure as M  # noqa: E402
import nightly as N  # noqa: E402
import review as RV  # noqa: E402

TEXT_FIELDS = ("before", "request", "answer", "next", "feedback", "errors")


def live_config() -> dict:
    import yaml  # noqa: PLC0415
    import deploy  # noqa: PLC0415 -- resolves the live config as every command does
    return yaml.safe_load(Path(deploy.CONFIG).read_text(encoding="utf-8")) or {}


def improve_dir(cfg: dict) -> Path:
    state = Path((cfg.get("paths") or {}).get("state") or "/var/lib/home-stack/state")
    d = Path(os.environ.get("HOME_STACK_IMPROVE_DIR") or state / "improve")
    for sub in ("", "inbox", "private", "work"):
        (d / sub).mkdir(parents=True, exist_ok=True)
        os.chmod(d / sub, 0o700)
    # What the Programmer reads first, where it can: the map and the rules,
    # refreshed from this checkout, and the lessons, seeded once and then the
    # household's (state -- they may name this house's things). The shim and
    # the docs come from the same copy, and only from one the shim can run
    # (see write_shim): a deployed copy may hold older docs as well.
    (d / "docs").mkdir(exist_ok=True)
    if W.write_shim(d):
        for src, name in ((HERE / "MAP.md", "MAP.md"), (HERE / "RULES.md", "RULES.md"),
                          (HERE.parent.parent / "CLAUDE.md", "CLAUDE.md")):
            if src.exists():
                (d / "docs" / name).write_text(src.read_text(encoding="utf-8"),
                                               encoding="utf-8")
    lessons = d / "lessons.md"
    if not lessons.exists() and (HERE / "lessons.seed.md").exists():
        lessons.write_text((HERE / "lessons.seed.md").read_text(encoding="utf-8"), encoding="utf-8")
    return d


def salt(d: Path) -> bytes:
    """The key the tokens are hashed with: stable across runs, so a name is the
    same token every night, and local, so a token cannot be reversed by
    hashing a guess."""
    p = d / "private" / "salt"
    if not p.exists():
        p.write_bytes(secrets.token_bytes(32))
        os.chmod(p, 0o600)
    return p.read_bytes()


def pseudonym(login: str, key: bytes) -> str:
    import hashlib  # noqa: PLC0415
    import hmac  # noqa: PLC0415
    return "member-" + hmac.new(key, login.encode(), hashlib.sha256).hexdigest()[:4]


def names_model(cfg: dict):
    """The local server the text roles use, and its model: the same one that
    reviews Studio frames. None when the house has no local text model."""
    models = (cfg.get("assistant") or {}).get("models") or {}
    spec = str(models.get("vision") or models.get("notifications") or "")
    prefix, _, model = spec.partition(":")
    if not prefix.startswith("ollama") or not model:
        return None
    sys.path.insert(0, str(HERE.parent))
    try:
        import ollama_instances  # noqa: PLC0415
        inst = ollama_instances.by_id(cfg)[ollama_instances.id_of_provider(
            ollama_instances.provider_of_prefix(prefix))]
        port = int(inst["port"])
    except Exception:  # noqa: BLE001
        return None
    return R.ollama_names(f"http://127.0.0.1:{port}", model)


def cmd_collect(args) -> int:
    cfg = live_config()
    state = Path((cfg.get("paths") or {}).get("state") or "/var/lib/home-stack/state")
    tz = ZoneInfo((cfg.get("site") or {}).get("timezone") or "UTC")
    d = improve_dir(cfg)
    key = salt(d)
    sanitize = R.sanitizer()
    if sanitize is None:
        print("  warning: deploy/sanitize-rules.local.py is missing, so the invented cast "
              "is not applied; the harvested names and the guard still are")
    model = None if args.no_model else names_model(cfg)
    if not args.no_model and model is None:
        print("  note: no local text model found; the name pass is skipped")
    red = R.Redactor(R.harvest(cfg, state), key, sanitize=sanitize, names_model=model)
    today = datetime.now(tz).date()
    days = [args.day] if args.day else [
        (today - timedelta(days=i)).isoformat() for i in range(args.days, 0, -1)]
    total = 0
    for day in days:
        out = collect_day(state, d, day, tz, args.sample, red, key)
        sig = Counter(s for e in out for s in e["signals"])
        print(f"  {day}: {len(out)} episode(s)"
              + (f", {sum(1 for e in out if e.get('sampled'))} sampled" if out else "")
              + (f"  [{', '.join(f'{k} {v}' for k, v in sig.most_common(6))}]" if sig else ""))
        total += len(out)
    if red.withheld:
        print(f"  withheld {red.withheld} episode(s): an identifier survived redaction")
    print(f"inbox: {total} episode(s) in {d / 'inbox'}")
    # Kept current beside the inbox: a plugin added since yesterday is a place
    # a fix may go today.
    RP.write(d, RP.discover(cfg))
    return 0


def collect_day(state: Path, d: Path, day: str, tz, sample: float, red, key: bytes) -> list[dict]:
    """One day's episodes, redacted, written to the inbox and returned."""
    out = []
    for ep in C.collect(state, day, tz=tz, sample=sample):
        ep = dict(ep, who=pseudonym(ep.pop("login"), key))
        clean = red.episode(ep, TEXT_FIELDS)
        if clean is not None:
            out.append(clean)
    path = d / "inbox" / f"{day}.jsonl"
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in out),
                   encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    return out


def cmd_review(args) -> int:
    """Yesterday's turns: collected and redacted as `collect` does, then written
    up by the Programmer's local model (review.py), or code only."""
    cfg = live_config()
    state = Path((cfg.get("paths") or {}).get("state") or "/var/lib/home-stack/state")
    tz = ZoneInfo((cfg.get("site") or {}).get("timezone") or "UTC")
    d = improve_dir(cfg)
    key = salt(d)
    red = R.Redactor(R.harvest(cfg, state), key, sanitize=R.sanitizer(),
                     names_model=None if args.no_model else names_model(cfg))
    day = args.day or (datetime.now(tz).date() - timedelta(days=1)).isoformat()
    eps = collect_day(state, d, day, tz, 0.0, red, key)
    model = None
    login = RV.recipient(cfg)
    if not args.no_model:
        # The reader's Programmer writes it, on Go (CLAUDE.md). Nobody named to
        # read it: nobody to run it as, and code only.
        import deploy  # noqa: PLC0415
        secret = _env_value(Path(deploy.SECRETS), "PROXY_SHARED_SECRET")
        port = int(((cfg.get("services") or {}).get("home-core") or {}).get("port") or 0)
        if login and secret and port:
            model = RV.programmer(port, secret, login)
        else:
            print("  note: no reader, portal port or proxy secret for the Programmer; code only")
    lang = str((cfg.get("locale") or {}).get("default") or "en")
    rep = RV.review(eps, state, model, lang)
    if args.dry_run:
        print(RV.markdown(day, rep))
        return 0
    path = RV.write(d, day, rep)
    print(f"review of {day}: {rep['flagged']} flagged, {len(rep['issues'])} issue(s), "
          f"{rep['source']} -> {path}")
    if not login:
        print("  not sent: assistant.improve.review.to names nobody")
        return 0
    post = _portal(cfg, login)
    if post is None:
        print("  not sent: no portal port or proxy secret")
        return 1
    today = datetime.now(tz).date().isoformat()
    try:
        # On a quiet night too: that is when a request goes stale.
        got = RV.deliver(day, today, rep, login, post, path, N.load(_db(state), login),
                         eps, _translator(lang), quiet=args.send_quiet)
    except (OSError, ValueError) as exc:
        print(f"  not filed: {exc}", file=sys.stderr)
        return 1
    print(f"  {got['new']} new cause(s), {got['again']} seen before, {got['stale']} closed as stale; "
          + ("sent to the chat" if got["sent"] else
             f"nothing to send (shown after {N.SHOW_NIGHTS} nights, or at once if severe)"))
    return 0


def _db(state: Path) -> Path:
    return state / "home-core" / "data" / "improve.db"


def _portal(cfg: dict, login: str):
    """The portal, as *login*; None when it cannot be reached as anybody."""
    import deploy  # noqa: PLC0415
    secret = _env_value(Path(deploy.SECRETS), "PROXY_SHARED_SECRET")
    port = int(((cfg.get("services") or {}).get("home-core") or {}).get("port") or 0)
    return RV.portal(port, secret, login) if secret and port else None


def _translator(lang: str):
    sys.path.insert(0, str(W.ROOT / "i18n"))
    from i18n import Translator  # noqa: PLC0415
    return Translator(W.ROOT / "i18n", default=lang)


def group(rows: list[dict], day: str, t, post=None) -> str:
    """The plan for putting the open nightly requests with one cause together,
    by the nightly review's own rules, and closing the stale ones as of *day*.
    Carried out with *post*, and not otherwise."""
    sets, stale = N.group(rows), N.expire(rows, day)
    lines = []
    for kept, others in sets:
        lines.append(f"#{kept['id']} takes {', '.join('#' + str(r['id']) for r in others)}"
                     f"  ({kept['cause'] or 'same words'}; {len(N.nights(kept))} nights)")
        lines += [f"      {r['title'][:100]}" for r in (kept, *others)]
    lines += [f"#{r['id']} closes as stale, last seen {N.nights(r)[-1]}  {r['title'][:80]}" for r in stale]
    left = [r for r in rows if r["nightly"] and r["status"] == "open" and not r["conv"]]
    lines.append(f"{sum(len(o) for _, o in sets)} joined to another, {len(stale)} stale, {len(left)} left open; "
                 f"of all, the person is shown {len(N.ranked(rows))}:")
    lines += [f"  #{r['id']}  {len(N.nights(r))} night(s)  {r['title'][:90]}" for r in N.ranked(rows)]
    if post is None:
        return "\n".join(lines + ["nothing changed: this is the plan (--apply carries it out)"])
    got = post("/improve/api/nightly", N.changes(rows, t))
    if not got.get("ok"):
        raise ValueError(f"the portal did not store it: {got.get('error') or got}")
    return "\n".join(lines + ["done"])


def cmd_group(args) -> int:
    if args.db and args.apply:
        print("improve: --db is for looking at a copy; --apply goes to the portal's own database", file=sys.stderr)
        return 2
    cfg = live_config()
    login = args.login or RV.recipient(cfg)
    if not login:
        print("improve: whose? assistant.improve.review.to names nobody; pass --login", file=sys.stderr)
        return 2
    tz = ZoneInfo((cfg.get("site") or {}).get("timezone") or "UTC")
    day = (datetime.now(tz).date() - timedelta(days=1)).isoformat()
    lang = str((cfg.get("locale") or {}).get("default") or "en")
    rows = N.load(Path(args.db) if args.db else _db(_state(cfg)), login)
    post = None
    if args.apply:
        post = _portal(cfg, login)
        if post is None:
            print("improve: no portal port or proxy secret to change it with", file=sys.stderr)
            return 1
    try:
        print(group(rows, day, _translator(lang), post))
    except (OSError, ValueError) as exc:
        print(f"improve: {exc}", file=sys.stderr)
        return 1
    return 0


def _env_value(path: Path, key: str) -> str:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return ""


def cmd_repos(args) -> int:
    cfg = live_config()
    repos = RP.discover(cfg)
    path = RP.write(improve_dir(cfg), repos)
    for r in repos:
        what = r["provides"]
        detail = ", ".join(what.get("services") or []) or what.get("about") or ""
        if what.get("env"):
            detail += f"  (assistant env: {', '.join(what['env'])})"
        print(f"  {r['name']:<18} {r['kind']:<7} {r['path']}")
        print(f"  {'':<18} {r['web'] or r['remote'] or 'no remote'}  on {r['branch'] or '?'}"
              f"{'' if r['clean'] else ', uncommitted changes'}")
        if detail:
            print(f"  {'':<18} {detail[:150]}")
    print(f"{len(repos)} repositor{'y' if len(repos) == 1 else 'ies'}, written to {path}")
    return 0


def cmd_inbox(args) -> int:
    d = improve_dir(live_config())
    files = sorted((d / "inbox").glob("*.jsonl"))
    if not files:
        print("the inbox is empty: run `./home-stack improve collect`")
        return 0
    for f in files[-args.days:]:
        eps = [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line]
        sig = Counter(s for e in eps for s in e["signals"])
        print(f"{f.stem}: {len(eps)}  " + ", ".join(f"{k} {v}" for k, v in sig.most_common(8)))
    return 0


def _work(fn):
    try:
        print(fn())
        return 0
    except W.WorkError as exc:
        print(f"improve: {exc}", file=sys.stderr)
        return 1


NOT_FILED = ("there is no fix request #{rid}. Only the person can file one: ask them to ask "
             "Alfred for it in the chat, then start with the number it gets. Work under a number "
             "nobody filed has no conversation to read an approval from, so it can never be "
             "published.")


def filed(state: Path, rid: str) -> bool:
    """Whether the portal filed request *rid* (improve.db)."""
    import sqlite3  # noqa: PLC0415
    db = state / "home-core" / "data" / "improve.db"
    if not str(rid).isdigit() or not db.exists():
        return False
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return con.execute("SELECT 1 FROM improve_requests WHERE id = ?", (int(rid),)).fetchone() is not None
    finally:
        con.close()


def cmd_start(args) -> int:
    cfg = live_config()
    d = improve_dir(cfg)
    state = Path((cfg.get("paths") or {}).get("state") or "/var/lib/home-stack/state")
    # A request the portal filed, never a number picked by whoever runs this:
    # #11 was started from an ordinary Programmer conversation before anyone
    # had filed it (2026-10-04), the fix was made and committed, and publishing
    # it was then refused for having no conversation to read the yes from.
    # Refused here instead, before any work, with what to do about it.
    if not filed(state, args.id):
        print("improve: " + NOT_FILED.format(rid=args.id), file=sys.stderr)
        return 1
    repos = RP.discover(cfg)
    RP.write(d, repos)
    return _work(lambda: f"worktree: {W.start(d, repos, args.id, args.repo)}\n"
                         f"edit there, then: improve commit {args.id} {args.repo} -m \"...\"")


def cmd_commit(args) -> int:
    cfg = live_config()
    d, repos = improve_dir(cfg), RP.discover(cfg)

    def run() -> str:
        out = W.commit(d, repos, args.id, args.repo, args.message, cfg)
        said = S.asked_ahead(d, repos, args.id, args.repo, _state(cfg))
        return out + (f"\nThe person already asked to {' and '.join(said)} this commit: do it now, "
                      "without asking again." if said else "")
    return _work(run)


def requests(state: Path, login: str | None = None, limit: int = 20) -> list[dict]:
    """Fix requests as the portal filed them (improve.db), newest first. Read
    only: the portal owns that database."""
    import sqlite3  # noqa: PLC0415
    db = state / "home-core" / "data" / "improve.db"
    if not db.exists():
        return []
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        sql = "SELECT id, username, created_at, status, problem FROM improve_requests"
        args: list = []
        if login:
            sql += " WHERE username = ?"
            args.append(login)
        rows = con.execute(sql + " ORDER BY id DESC LIMIT ?", args + [limit]).fetchall()
    finally:
        con.close()
    return [{"id": r[0], "login": r[1], "created": r[2], "status": r[3], "problem": r[4]}
            for r in rows]


CLOSED_AS = ("fixed", "obsolete", "duplicate", "wontfix")


def close(state: Path, rid: int, status: str, note: str, post=None) -> dict:
    """Close one fix request: a status and why.

    Through the portal, which owns improve.db (root's, in its container) and
    is the one writer: as the request's owner, the way the nightly review
    files them (`review.portal`). Nothing closed one before this -- every
    request the reviews filed stayed `open`, the fixed beside the real ones
    (27 on 2026-12-06). `post(login)` is injected by tests."""
    if status not in CLOSED_AS:
        raise ValueError(f"close as one of {', '.join(CLOSED_AS)}")
    note = " ".join(str(note or "").split())
    if not note:
        raise ValueError("say why (-m): the person reads it")
    owner = next((q["login"] for q in requests(state, limit=100000) if q["id"] == rid), None)
    if owner is None:
        raise ValueError(f"no fix request #{rid}")
    if post is None:
        import deploy  # noqa: PLC0415
        cfg = live_config()
        secret = _env_value(Path(deploy.SECRETS), "PROXY_SHARED_SECRET")
        port = int(((cfg.get("services") or {}).get("home-core") or {}).get("port") or 0)
        if not (secret and port):
            raise ValueError("no portal port or proxy secret to close it with")
        post = lambda login: RV.portal(port, secret, login)  # noqa: E731
    try:
        out = post(owner)(f"/improve/api/requests/{rid}/close", {"status": status, "note": note})
    except OSError as exc:
        raise ValueError(f"the portal did not close #{rid}: {exc}") from exc
    if not out.get("ok"):
        raise ValueError(f"the portal did not close #{rid}: {out.get('error') or out}")
    return out


def cmd_close(args) -> int:
    try:
        for rid in args.id:
            out = close(_state(live_config()), int(str(rid).lstrip("#")), args.as_, args.message)
            print(f"#{out['id']}  {out['was']} -> {out['now']}  {' '.join(str(out.get('problem') or '').split())[:90]}")
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


def fix_state(live: str | None, fix: str, rid: str) -> str:
    """What `improve list` says about one fix: published, commits to publish,
    or nothing committed.

    "Published" by the same test `improve deploy` applies (`ship._published`:
    ancestry, or the same changes by content), plus a commit in HEAD naming
    the request -- a branch with no commits of its own is trivially an
    ancestor. By ancestry alone, a fix merged through a pull request and
    caught up with `git pull --rebase` read here as commits still to publish
    while deploy treated it as published."""
    if not live:
        return "nothing committed"
    published = S._published(live, fix) and bool(W._git(
        live, "log", "--format=%h", "--fixed-strings",
        f"--grep=Fix request #{rid},", "HEAD", "-n", "1", check=False))
    if published:
        return "published"
    n = len(S._new_commits(live, fix))
    return f"{n} commit(s) to publish" if n else "nothing committed"


def cmd_list(args) -> int:
    import datetime  # noqa: PLC0415
    cfg = live_config()
    state = Path((cfg.get("paths") or {}).get("state") or "/var/lib/home-stack/state")
    d = improve_dir(cfg)
    repos = {r["name"]: r for r in RP.discover(cfg)}
    reqs = requests(state, args.login)
    if not reqs:
        print("no fix requests")
        return 0
    for q in reqs:
        when = datetime.datetime.fromtimestamp(q["created"]).strftime("%Y-%m-%d %H:%M")
        print(f"#{q['id']}  {q['status']:<13} {when}  {' '.join(q['problem'].split())[:110]}")
        for wt in sorted(p for p in (d / "work").glob(f"{q['id']}-*") if p.is_dir()):
            name = wt.name.split("-", 1)[1]
            live = (repos.get(name) or {}).get("path")
            fix = W.branch(repos[name], q["id"]) if name in repos else f"improve/{q['id']}"
            state_ = fix_state(live, fix, q["id"])
            dirty = len(W._changed(wt))
            print(f"      {name:<16} {state_}{f', {dirty} uncommitted' if dirty else ''}  {wt}")
    return 0


def _state(cfg: dict) -> Path:
    return Path((cfg.get("paths") or {}).get("state") or "/var/lib/home-stack/state")


def cmd_measure(args) -> int:
    try:
        print(M.KINDS[args.what](_state(live_config()), args.days))
        return 0
    except FileNotFoundError as exc:
        print(f"improve: {exc}", file=sys.stderr)
        return 1


def cmd_test(args) -> int:
    cfg = live_config()
    try:
        rec = K.run_tests(improve_dir(cfg), RP.discover(cfg), args.id, args.repo)
    except W.WorkError as exc:
        print(f"improve: {exc}", file=sys.stderr)
        return 1
    if not rec["suites"]:
        print("no test suite covers what changed")
    for s in rec["suites"]:
        print(f"{'ok  ' if s['ok'] else 'FAIL'} {s['suite']} ({s['seconds']}s)"
              + ("" if s["ok"] else "\n      " + "\n      ".join(s["tail"])))
    print("tests pass" if rec["ok"] else "tests FAIL -- improve commit will refuse this change")
    return 0 if rec["ok"] else 1


def cmd_bench(args) -> int:
    cfg = live_config()
    model = args.model or str(((cfg.get("assistant") or {}).get("models") or {}).get("everyday") or "")
    if not model:
        print("improve: no everyday model in the config; pass --model", file=sys.stderr)
        return 1
    state = _state(cfg)
    try:
        rec = K.run_bench(improve_dir(cfg), RP.discover(cfg), args.id, args.repo, args.container,
                          model, args.roles, args.repeat,
                          busy=lambda: S.deploy_running() or S.bench_running(state))
    except W.WorkError as exc:
        print(f"improve: {exc}", file=sys.stderr)
        return 1
    for role, t in rec["table"].items():
        mark = "  worse" if role in rec["worse"] else ""
        print(f"  {role:<12} before {t['before']}/{t['total']}  after {t['after']}/{t['total']}{mark}")
    if not rec["ran"]:
        print(f"the benchmark did not run: {rec['why']}")
        print("that is not a pass -- improve commit will refuse this change. Say so to the person: "
              "what to fix is the benchmark or the model, not this change")
        return 1
    fails = sorted(set(sum((r["failing"] for r in rec["runs"]["after"]), [])))
    if fails:
        print("  failing after: " + ", ".join(fails))
    print("no role got worse" if rec["ok"] else "a role got worse -- improve commit will refuse this change")
    return 0 if rec["ok"] else 1


def cmd_lesson(args) -> int:
    import datetime  # noqa: PLC0415
    d = improve_dir(live_config())
    text = " ".join(args.text.split())
    if len(text) < 15:
        print("improve: a lesson is a sentence: what went wrong, and what to do instead",
              file=sys.stderr)
        return 1
    with (d / "lessons.md").open("a", encoding="utf-8") as fh:
        fh.write(f"- {text} ({datetime.date.today().isoformat()})\n")
    print("added to lessons.md")
    return 0


def cmd_publish(args) -> int:
    cfg = live_config()
    return _work(lambda: S.publish(improve_dir(cfg), RP.discover(cfg), args.id, args.repo,
                                   _state(cfg)))


def cmd_deploy(args) -> int:
    cfg = live_config()
    state = Path((cfg.get("paths") or {}).get("state") or "/var/lib/home-stack/state")
    return _work(lambda: S.deploy(improve_dir(cfg), RP.discover(cfg), args.id, args.repo, state))


def cmd_status(args) -> int:
    return _work(lambda: W.status(improve_dir(live_config()), args.id))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="home-stack improve")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect", help="episodes, redacted, into the inbox")
    c.add_argument("--day", help="one local day, YYYY-MM-DD")
    c.add_argument("--days", type=int, default=1, help="the last N days before today")
    c.add_argument("--sample", type=float, default=0.08,
                   help="share of episodes without a signal to keep")
    c.add_argument("--no-model", action="store_true", help="skip the local model's name pass")
    c.set_defaults(func=cmd_collect)
    i = sub.add_parser("inbox", help="what the inbox holds")
    i.add_argument("--days", type=int, default=14)
    i.set_defaults(func=cmd_inbox)
    rv = sub.add_parser("review", help="yesterday, written up as issues (the 2am timer)")
    rv.add_argument("--day", help="YYYY-MM-DD, the house's local day (default: yesterday)")
    rv.add_argument("--no-model", action="store_true", help="code only")
    rv.add_argument("--send-quiet", action="store_true", help="send even when nothing was flagged")
    rv.add_argument("--dry-run", action="store_true", help="print the report instead of saving it (the inbox is still refreshed)")
    rv.set_defaults(func=cmd_review)
    r = sub.add_parser("repos", help="where a fix may be made")
    r.set_defaults(func=cmd_repos)
    s = sub.add_parser("start", help="a worktree for a fix request")
    s.add_argument("id")
    s.add_argument("repo")
    s.set_defaults(func=cmd_start)
    c2 = sub.add_parser("commit", help="commit a fix request's change")
    c2.add_argument("id")
    c2.add_argument("repo")
    c2.add_argument("-m", "--message", required=True)
    c2.set_defaults(func=cmd_commit)
    st = sub.add_parser("status", help="a fix request's worktrees")
    st.add_argument("id")
    st.set_defaults(func=cmd_status)
    ls = sub.add_parser("list", help="fix requests and where each stands")
    ls.add_argument("--login", help="only this person's")
    ls.set_defaults(func=cmd_list)
    cl = sub.add_parser("close", help="close fix requests: fixed, obsolete, duplicate or wontfix, and why")
    cl.add_argument("id", nargs="+")
    cl.add_argument("--as", dest="as_", required=True, choices=CLOSED_AS)
    cl.add_argument("-m", "--message", required=True, help="why, in a sentence the person reads")
    cl.set_defaults(func=cmd_close)
    gr = sub.add_parser("group", help="put the open nightly requests with one cause together")
    gr.add_argument("--apply", action="store_true", help="do it (default: show the plan)")
    gr.add_argument("--login", help="whose (default: who reads the nightly review)")
    gr.add_argument("--db", help="plan for a copy of improve.db instead")
    gr.set_defaults(func=cmd_group)
    ms = sub.add_parser("measure", help="numbers from usage.db")
    ms.add_argument("what", choices=sorted(M.KINDS))
    ms.add_argument("--days", type=int, default=7)
    ms.set_defaults(func=cmd_measure)
    ts = sub.add_parser("test", help="the test suites of what a worktree changed")
    ts.add_argument("id")
    ts.add_argument("repo")
    ts.set_defaults(func=cmd_test)
    bn = sub.add_parser("bench", help="the benchmark before and after a change")
    bn.add_argument("id")
    bn.add_argument("repo")
    bn.add_argument("--roles", default=K.DEFAULT_ROLES)
    bn.add_argument("--repeat", type=int, default=1)
    bn.add_argument("--container", default="nanobot-user1",
                    help="the assistant container to run it in")
    bn.add_argument("--model", default="", help="default: the everyday model")
    bn.set_defaults(func=cmd_bench)
    le = sub.add_parser("lesson", help="add a lesson for the next time")
    le.add_argument("text")
    le.set_defaults(func=cmd_lesson)
    pb = sub.add_parser("publish", help="put a committed fix on its repository")
    pb.add_argument("id")
    pb.add_argument("repo")
    pb.set_defaults(func=cmd_publish)
    dp = sub.add_parser("deploy", help="deploy a published fix")
    dp.add_argument("id")
    dp.add_argument("repo")
    dp.set_defaults(func=cmd_deploy)
    args = ap.parse_args(argv)
    if getattr(args, "day", None):
        date.fromisoformat(args.day)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
