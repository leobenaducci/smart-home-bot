"""Goals: one thing a person wants, worked on by several professions.

The board is Vikunja (deploy/units/tracker), an open source task tracker that
only this portal talks to. Each person has an account there, made and signed in
from here, so nobody has a second password; under it, one bot account per
profession, so what the Architect did is signed by the Architect. A person's
space is a project, each goal is a project inside it, and the bots are members
of the space.

What this file adds is the work: when a goal is running, a task that belongs to
a profession and waits for nothing is handed to that profession, with what the
tasks before it delivered. Its answer goes on the task as a comment. A task
that belongs to the person is said to them once and waited for.

Nothing here imports the portal: app.py hands over what it needs (`Hooks`), and
test_goals.py hands over stand-ins.
"""
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import threading
import time

import requests

log = logging.getLogger('goals')

ME = 'me'                       # a task that is the person's own
MAX_TASKS = 25                  # per goal: a profession that adds work cannot add it for ever
TRIES = 2                       # a task whose turn broke is tried again once
TITLE_MAX, TEXT_MAX = 200, 8000
RESULT_IN_BRIEF = 3500          # of each earlier task's result, in the next one's brief

# What a bot may do with its token: read the board, write on tasks. It cannot
# delete, share, or make projects.
BOT_CAN = {
    'projects': ('read_all', 'read_one'),
    'tasks': ('create', 'read_all', 'read_one', 'update'),
    'tasks_assignees': ('create', 'read_all'),
    'tasks_comments': ('create', 'read_all', 'read_one'),
    'tasks_relations': ('create',),
}

_RESULT = re.compile(r'^\W*RESULT\W*:\W*(done|needs[ _-]you)\b[\s*_]*[:\-\u2013\u2014.]*\s*(.*)$', re.I)


class GoalError(Exception):
    """Something the person or the assistant can act on, in one line."""


class TrackerDown(GoalError):
    pass


def parse_result(answer):
    """(what they wrote, 'done' | 'waiting', the question). Whoever does not say
    it is finished has not finished: somebody looks at it."""
    lines = str(answer or '').rstrip().split('\n')
    for i in range(len(lines) - 1, max(-1, len(lines) - 6), -1):
        m = _RESULT.match(lines[i].strip())
        if m:
            rest = '\n'.join(lines[i + 1:]).strip()
            said = ' '.join(x for x in (m.group(2).strip(' *_'), rest) if x)
            body = '\n'.join(lines[:i]).rstrip()
            return body, ('done' if m.group(1).lower() == 'done' else 'waiting'), said
    return '\n'.join(lines).strip(), 'waiting', ''


class Tracker:
    """Vikunja's API, as one person or one of their bots."""

    def __init__(self, url, session=None):
        self.url, self.secret = url.rstrip('/'), b''     # Goals.init_db gives it its key
        self._http = session or requests       # no session: it would keep one person's cookies for the next
        self._jwt = {}          # handle -> (token, until)
        self._lock = threading.Lock()

    def password(self, login):
        return hmac.new(self.secret, f'tracker:{login}'.encode(), hashlib.sha256).hexdigest()

    def raw(self, method, path, token=None, body=None, timeout=20):
        try:
            return self._http.request(
                method, f'{self.url}/api/v2{path}', json=body, timeout=timeout,
                headers={'Authorization': f'Bearer {token}'} if token else {})
        except requests.RequestException as e:
            raise TrackerDown(f'the goals board is not answering ({type(e).__name__})') from e

    def call(self, method, path, token=None, body=None):
        r = self.raw(method, path, token, body)
        if r.status_code >= 500:
            raise TrackerDown(f'the goals board answered HTTP {r.status_code}')
        if not r.ok:
            try:
                why = r.json()
                why = why.get('message') or why.get('detail') or why.get('title')
            except ValueError:
                why = ''
            err = GoalError(f'the goals board refused: {why or r.status_code}')
            err.status = r.status_code
            raise err
        return r.json() if r.content else None

    def pages(self, path, token):
        sep, out, page = '&' if '?' in path else '?', [], 1
        while page <= 20:
            got = self.call('GET', f'{path}{sep}page={page}', token) or {}
            items = got.get('items') if isinstance(got, dict) else got
            out += items or []
            if not items or page >= int((got.get('total_pages') if isinstance(got, dict) else 1) or 1):
                break
            page += 1
        return out

    def login(self, login, handle):
        return self.raw('POST', '/login', body={'username': handle, 'password': self.password(login)})

    def register(self, login, handle):
        return self.raw('POST', '/register', body={
            'username': handle, 'email': f'{handle}@tracker.invalid', 'password': self.password(login)})

    def token(self, login, handle, lasting=120):
        with self._lock:
            tok, until = self._jwt.get(handle, ('', 0))
            if tok and until > time.time() + lasting:
                return tok
        r = self.login(login, handle)
        if not r.ok:
            raise TrackerDown(f'could not sign in to the goals board (HTTP {r.status_code})')
        tok = r.json()['token']
        with self._lock:
            self._jwt[handle] = (tok, (jwt_claims(tok).get('exp') or 0))
        return tok


def jwt_claims(token):
    """What a token says, unchecked: the board checks it, this only reads it."""
    try:
        part = token.split('.')[1]
        out = json.loads(base64.urlsafe_b64decode(part + '=' * (-len(part) % 4)))
        return out if isinstance(out, dict) else {}
    except (IndexError, ValueError, UnicodeDecodeError):
        return {}


# What the board calls the languages this stack speaks.
LATELY_S = 30 * 86400        # how long a finished goal is still looked at
BOARD_LANGUAGES = {'de': 'de-DE', 'es': 'es-ES', 'fr': 'fr-FR', 'it': 'it-IT', 'ja': 'ja-JP', 'zh': 'zh-CN'}


class Hooks:
    """What the portal lends this file.

    professions    {space: title} a goal may use
    name_of(login), handle_of(login), language_of(login), timezone
    say(login, goal, head, text, push)   a line in the conversation that asked
    text(login, key, **params)           a translated string
    may_spend(login)                     False while the spending limit holds
    enqueue(login, space, brief, task)   -> commission id
    outcome(id)                          -> {'status', 'answer', 'error'} or None
    link(text)                           download: links made absolute
    """

    def __init__(self, **kw):
        self.__dict__.update(kw)


class Goals:
    def __init__(self, tracker, db_path, hooks):
        self.tracker, self.db_path, self.hooks = tracker, db_path, hooks
        self._ticking = {}
        self._guard = threading.Lock()

    # --- what is kept here ---

    def _db(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute('PRAGMA busy_timeout=5000')
        conn.row_factory = sqlite3.Row
        return conn

    def init_db(self):
        conn = self._db()
        try:
            conn.executescript("""
                -- A person's account on the board, and the project that is their space.
                CREATE TABLE IF NOT EXISTS goal_accounts (
                    username TEXT PRIMARY KEY, handle TEXT NOT NULL UNIQUE, space_id INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS goal_bots (
                    username TEXT NOT NULL, space TEXT NOT NULL, user_id INTEGER NOT NULL, token TEXT NOT NULL,
                    PRIMARY KEY (username, space));
                CREATE TABLE IF NOT EXISTS goals (
                    project INTEGER PRIMARY KEY, username TEXT NOT NULL, title TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'draft',      -- draft | running | paused | done
                    day TEXT NOT NULL DEFAULT '', conv INTEGER NOT NULL DEFAULT 0, space TEXT NOT NULL DEFAULT '',
                    created INTEGER NOT NULL, updated INTEGER NOT NULL);
                -- One task's turn: who has it, how it went, and the last thing the
                -- person had written on it when it was handed over.
                CREATE TABLE IF NOT EXISTS goal_work (
                    task INTEGER PRIMARY KEY, project INTEGER NOT NULL, username TEXT NOT NULL,
                    status TEXT NOT NULL,                     -- working | waiting | failed | yours | done
                    commission TEXT NOT NULL DEFAULT '', tries INTEGER NOT NULL DEFAULT 0,
                    seen INTEGER NOT NULL DEFAULT 0, question TEXT NOT NULL DEFAULT '', updated INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS idx_goals_user ON goals(username, state);
                CREATE TABLE IF NOT EXISTS goal_key (id INTEGER PRIMARY KEY CHECK (id = 1), key TEXT NOT NULL);
            """)
            # What the people's hidden passwords are made from. Its own and kept
            # beside the accounts: made from the stack's shared secret, rotating
            # that one would lock everybody out of their goals.
            conn.execute('INSERT OR IGNORE INTO goal_key (id, key) VALUES (1, ?)', (secrets.token_hex(32),))
            conn.commit()
            self.tracker.secret = conn.execute('SELECT key FROM goal_key').fetchone()[0].encode()
        finally:
            conn.close()

    def _rows(self, sql, args=()):
        conn = self._db()
        try:
            return [dict(r) for r in conn.execute(sql, args)]
        finally:
            conn.close()

    def _run(self, sql, args=()):
        conn = self._db()
        try:
            n = conn.execute(sql, args).rowcount
            conn.commit()
            return n
        finally:
            conn.close()

    def _work(self, task, project, login, **f):
        f['updated'] = int(time.time())
        cols = ', '.join(f)
        self._run(f'INSERT INTO goal_work (task, project, username, {cols}{"" if "status" in f else ", status"}) '
                  f'VALUES (?, ?, ?, {", ".join("?" * len(f))}{"" if "status" in f else ", ''"}) '
                  f'ON CONFLICT(task) DO UPDATE SET {", ".join(f"{k} = excluded.{k}" for k in f)}',
                  (task, project, login, *f.values()))

    # --- accounts ---

    def account(self, login):
        """The person's account on the board, made the first time."""
        row = self._rows('SELECT * FROM goal_accounts WHERE username = ?', (login,))
        if row:
            return row[0]
        base = re.sub(r'[^a-z0-9]+', '', str(self.hooks.handle_of(login) or '').lower())[:24] or 'person'
        for n in range(1, 10):
            handle = base if n == 1 else f'{base}{n}'
            if self.tracker.login(login, handle).ok or self.tracker.register(login, handle).ok:
                break
        else:
            raise TrackerDown('could not make an account on the goals board')
        self._run('INSERT OR IGNORE INTO goal_accounts (username, handle) VALUES (?, ?)', (login, handle))
        try:
            self.tracker.call('PATCH', '/user/settings/general', self.tracker.token(login, handle), {
                'name': self.hooks.name_of(login), 'language': BOARD_LANGUAGES.get(self.hooks.language_of(login), 'en'),
                'timezone': self.hooks.timezone, 'week_start': 1})
        except GoalError as e:      # a name and a language: the board works without them
            log.warning('goals: settings of %s not saved: %s', handle, e)
        return self._rows('SELECT * FROM goal_accounts WHERE username = ?', (login,))[0]

    def ready(self, login):
        """(token, account, bots): the space and every profession's bot in it."""
        acc = self.account(login)
        tok = self.tracker.token(login, acc['handle'])
        call = self.tracker.call
        if not acc['space_id']:
            acc['space_id'] = call('POST', '/projects', tok, {
                'title': self.hooks.text(login, 'goals.space', name=self.hooks.name_of(login))})['id']
            self._run('UPDATE goal_accounts SET space_id = ? WHERE username = ?', (acc['space_id'], login))
        bots = {r['space']: r for r in self._rows('SELECT * FROM goal_bots WHERE username = ?', (login,))}
        missing = [s for s in self.hooks.professions if s not in bots]
        if missing:
            have = {b['username']: b['id'] for b in self.tracker.pages('/user/bots', tok)}
            routes = call('GET', '/routes', tok)
            can = {g: [p for p in ps if p in (routes.get(g) or {})] for g, ps in BOT_CAN.items()}
            for space in missing:
                name = f'bot-{acc["handle"]}-{space}'
                uid = have.get(name) or call('POST', '/user/bots', tok, {
                    'username': name, 'name': self.hooks.professions[space]})['id']
                try:
                    call('POST', f'/projects/{acc["space_id"]}/users', tok, {'username': name, 'permission': 1})
                except GoalError as e:
                    if getattr(e, 'status', 0) not in (400, 409):   # already there
                        raise
                token = call('POST', '/tokens', tok, {
                    'title': 'portal', 'owner_id': uid, 'permissions': can,
                    'expires_at': '2099-01-01T00:00:00Z'})['token']
                self._run('INSERT OR REPLACE INTO goal_bots (username, space, user_id, token) VALUES (?,?,?,?)',
                          (login, space, uid, token))
                bots[space] = {'space': space, 'user_id': uid, 'token': token}
        return tok, acc, bots

    # --- the board, read ---

    def mine(self, login, which):
        """The goal somebody means: its number or (part of) its title."""
        rows = self._rows('SELECT * FROM goals WHERE username = ? ORDER BY updated DESC', (login,))
        key = ' '.join(str(which or '').split()).lower()
        hit = [r for r in rows if str(r['project']) == key.lstrip('#') or r['title'].lower() == key]
        hit = hit or ([r for r in rows if key in r['title'].lower()] if key else
                      [r for r in rows if r['state'] in ('running', 'paused', 'draft')])
        if len(hit) == 1:
            return hit[0]
        names = ', '.join(f'"{r["title"]}"' for r in (hit or rows)[:8])
        raise GoalError(f'which goal? {names}' if names else 'there are no goals yet')

    def board(self, goal, token, bots):
        """A goal's tasks as this file thinks of them, in the order they were made."""
        who = {b['user_id']: s for s, b in bots.items()}
        owned = set(who)
        work = {w['task']: w for w in self._rows('SELECT * FROM goal_work WHERE project = ?', (goal['project'],))}
        out = []
        for t in self.tracker.pages(f'/projects/{goal["project"]}/tasks?expand=comments&format=markdown', token):
            hands = [a['id'] for a in t.get('assignees') or []]
            notes = [{'id': c['id'], 'by': who.get((c.get('author') or {}).get('id'), ME),
                      'text': c.get('comment') or ''} for c in t.get('comments') or []]
            out.append({
                'id': t['id'], 'n': t.get('index') or t['id'], 'title': t['title'],
                'detail': t.get('description') or '', 'done': bool(t.get('done')),
                'who': next((who[h] for h in hands if h in owned), ME if hands else ''),
                'after': [x['id'] for x in (t.get('related_tasks') or {}).get('blocked') or []],
                'open_after': [x['id'] for x in (t.get('related_tasks') or {}).get('blocked') or [] if not x.get('done')],
                'notes': notes, 'work': work.get(t['id'])})
        return sorted(out, key=lambda t: t['id'])

    def public(self, goal, tasks):
        """A goal as an assistant reads it."""
        num = {t['id']: t['n'] for t in tasks}
        rows = []
        for t in tasks:
            w = t['work'] or {}
            row = {'n': t['n'], 'title': t['title'], 'who': t['who'] or 'nobody',
                   'state': 'done' if t['done'] else 'working' if w.get('status') == 'working'
                   else 'waiting for the person' if w.get('status') in ('waiting', 'failed') or
                   (t['who'] in (ME, '') and not t['open_after'])
                   else 'waits for other tasks' if t['open_after'] else 'ready'}
            if t['open_after']:
                row['after'] = [num.get(i, i) for i in t['open_after']]
            if w.get('question') and not t['done']:
                row['question'] = w['question']
            last = next((c['text'] for c in reversed(t['notes']) if c['by'] != ME), '')
            if last:
                row['result'] = last[:1200]
            rows.append(row)
        return {'goal': goal['title'], 'number': goal['project'], 'state': goal['state'],
                'done': sum(t['done'] for t in tasks), 'of': len(tasks), 'tasks': rows,
                'page': f'/tracker/_enter?to=/projects/{goal["project"]}'}

    # --- what an assistant may ask ---

    def list(self, login):
        rows = self._rows('SELECT * FROM goals WHERE username = ? ORDER BY updated DESC LIMIT 30', (login,))
        return {'goals': [{'number': r['project'], 'goal': r['title'], 'state': r['state']} for r in rows]}

    def show(self, login, goal=None):
        g = self.mine(login, goal)
        tok, _acc, bots = self.ready(login)
        return self.public(g, self.board(g, tok, bots))

    def _spec(self, spec, login):
        if isinstance(spec, str):
            spec = {'title': spec}
        if not isinstance(spec, dict):
            raise GoalError('each task is {"title", "who", "detail", "after"}')
        title = ' '.join(str(spec.get('title') or '').split())[:TITLE_MAX]
        if not title:
            raise GoalError('a task needs a title')
        who = str(spec.get('who') or ME).strip().lower()
        who = ME if who in (ME, 'person', 'yo', 'you', login) else who
        if who != ME and who not in self.hooks.professions:
            raise GoalError(f'nobody here is called {who!r}: one of {ME}, {", ".join(self.hooks.professions)}')
        after = spec.get('after') or []
        after = after if isinstance(after, list) else [after]
        try:
            after = [int(str(a).lstrip('#')) for a in after]
        except ValueError:
            raise GoalError('`after` is the numbers of the tasks this one waits for') from None
        due = str(spec.get('due') or '')
        if due and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', due):
            raise GoalError('`due` is a date like 2027-03-15')
        return {'title': title, 'detail': str(spec.get('detail') or '')[:TEXT_MAX], 'who': who,
                'after': after, 'due': due}

    def _put(self, project, spec, token, acc_id, bots):
        body = {'title': spec['title'], 'description': spec['detail']}
        if spec['due']:
            body['due_date'] = f'{spec["due"]}T12:00:00Z'
        made = self.tracker.call('POST', f'/projects/{project}/tasks?format=markdown', token, body)
        uid = acc_id if spec['who'] == ME else bots[spec['who']]['user_id']
        self.tracker.call('POST', f'/tasks/{made["id"]}/assignees', token, {'user_id': uid})
        return made

    def _order(self, project, ids, tok, at=1):
        """The board puts what is new on top, which reads a plan backwards."""
        try:
            for view in self.tracker.pages(f'/projects/{project}/views', tok):
                if view.get('view_kind') != 'gantt':
                    for i, tid in enumerate(ids, at):
                        self.tracker.call('PUT', f'/tasks/{tid}/position', tok,
                                          {'project_view_id': view['id'], 'position': i * 65536})
        except GoalError as e:                 # only the order it is drawn in
            log.warning('goals: could not put project %s in order: %s', project, e)

    def create(self, login, title, why='', tasks=(), day='', conv=0, space=''):
        """A goal and its tasks, as a draft: nothing is worked on until `start`."""
        title = ' '.join(str(title or '').split())[:TITLE_MAX]
        if not title:
            raise GoalError('a goal needs a title')
        if not isinstance(tasks, (list, tuple)) or not tasks:
            raise GoalError('a goal needs its tasks')
        if len(tasks) > MAX_TASKS:
            raise GoalError(f'at most {MAX_TASKS} tasks in a goal: make them bigger, or two goals')
        if self._rows("SELECT 1 FROM goals WHERE username = ? AND title = ? AND state != 'done'", (login, title)):
            raise GoalError(f'there is already a goal called "{title}": use `show`, or `add` to give it tasks')
        specs = [self._spec(s, login) for s in tasks]
        for i, s in enumerate(specs, 1):       # its number is its place in the list, so order is the plan
            if any(not 1 <= a < i for a in s['after']):
                raise GoalError(f'task {i} ("{s["title"]}") can only wait for tasks before it in the list')
        tok, acc, bots = self.ready(login)
        me = jwt_claims(tok).get('id')
        project = self.tracker.call('POST', '/projects?format=markdown', tok, {
            'title': title, 'description': str(why or '')[:TEXT_MAX], 'parent_project_id': acc['space_id']})['id']
        made = []
        try:
            for s in specs:
                made.append(self._put(project, s, tok, me, bots)['id'])
                for a in s['after']:
                    self.tracker.call('POST', f'/tasks/{made[-1]}/relations', tok, {
                        'other_task_id': made[a - 1], 'relation_kind': 'blocked'})
        except GoalError:
            self.tracker.raw('DELETE', f'/projects/{project}', tok)       # half a plan is worse than none
            raise
        self._order(project, made, tok)
        now = int(time.time())
        self._run('INSERT INTO goals (project, username, title, day, conv, space, created, updated) '
                  'VALUES (?,?,?,?,?,?,?,?)', (project, login, title, day, int(conv or 0), space or '', now, now))
        g = self.mine(login, project)
        return self.public(g, self.board(g, tok, bots))

    def add(self, login, goal, task, by=None):
        """One more task, by the person's assistant or by a profession at work."""
        g = self.mine(login, goal)
        spec = self._spec(task, login)
        tok, _acc, bots = self.ready(login)
        tasks = self.board(g, tok, bots)
        if len(tasks) >= MAX_TASKS:
            raise GoalError(f'this goal already has {MAX_TASKS} tasks')
        num = {t['n']: t['id'] for t in tasks}
        if any(a not in num for a in spec['after']):
            raise GoalError(f'`after` names a task that is not there: they are {sorted(num)}')
        made = self._put(g['project'], spec, bots[by]['token'] if by in bots else tok,
                         jwt_claims(tok).get('id'), bots)
        for a in spec['after']:
            self.tracker.call('POST', f'/tasks/{made["id"]}/relations', tok, {
                'other_task_id': num[a], 'relation_kind': 'blocked'})
        self._order(g['project'], [made['id']], tok, at=len(tasks) + 1)
        if g['state'] == 'done':
            self._state(g, 'running')
        self.wake(login)
        return self.public(g, self.board(g, tok, bots))

    def _state(self, g, state):
        g['state'] = state
        self._run('UPDATE goals SET state = ?, updated = ? WHERE project = ?', (state, int(time.time()), g['project']))

    def start(self, login, goal=None, day=None, conv=None, space=None):
        g = self.mine(login, goal)
        if conv:                               # what comes back goes where they said go
            self._run('UPDATE goals SET day = ?, conv = ?, space = ? WHERE project = ?',
                      (day or '', int(conv), space or '', g['project']))
        self._state(g, 'running')
        self.wake(login)
        return {**self.show(login, g['project']), 'started': True}

    def pause(self, login, goal=None):
        g = self.mine(login, goal)
        self._state(g, 'paused')
        return {'goal': g['title'], 'state': 'paused',
                'note': 'whoever is in the middle of a task finishes it; nobody starts another'}

    def drop(self, login, goal=None):
        """The person does not want it any more. Archived on the board, not deleted: what was
        delivered may still be wanted, and they can bring it back there."""
        g = self.mine(login, goal)
        try:
            self.tracker.call('PATCH', f'/projects/{g["project"]}', self.ready(login)[0], {'is_archived': True})
        except GoalError as e:
            if getattr(e, 'status', 0) not in (403, 404):      # already gone from the board
                raise
        self._run('DELETE FROM goal_work WHERE project = ?', (g['project'],))
        self._run('DELETE FROM goals WHERE project = ?', (g['project'],))
        return {'goal': g['title'], 'state': 'dropped', 'note': 'the board keeps it among its archived projects'}

    def _task(self, login, goal, n):
        g = self.mine(login, goal)
        tok, _acc, bots = self.ready(login)
        hit = next((t for t in self.board(g, tok, bots) if str(t['n']) == str(n).lstrip('#')), None)
        if not hit:
            raise GoalError(f'"{g["title"]}" has no task {n}')
        return g, hit, tok

    def answer(self, login, goal, n, text):
        """What the person says about a task: it goes on it, and whoever has it takes it up again."""
        text = str(text or '').strip()[:TEXT_MAX]
        if not text:
            raise GoalError('`text` is missing: what the person says')
        g, t, tok = self._task(login, goal, n)
        self.tracker.call('POST', f'/tasks/{t["id"]}/comments?format=markdown', tok, {'comment': text})
        if t['done'] and t['who'] != ME:       # not happy with it: it is open again
            self.tracker.call('PATCH', f'/tasks/{t["id"]}', tok, {'done': False})
            if g['state'] == 'done':
                self._state(g, 'running')
        self.wake(login)
        return {'ok': True, 'task': t['title'], 'goal_state': g['state']}

    def done(self, login, goal, n):
        g, t, tok = self._task(login, goal, n)
        self.tracker.call('PATCH', f'/tasks/{t["id"]}', tok, {'done': True})
        self.wake(login)
        return {'ok': True, 'task': t['title'], 'goal_state': g['state']}

    # --- the work ---

    def brief(self, g, t, tasks, login):
        by_id = {x['id']: x for x in tasks}
        num = {x['id']: x['n'] for x in tasks}
        lines = [f'# The goal: {g["title"]}', '']
        why = self.tracker.call('GET', f'/projects/{g["project"]}?format=markdown',
                                self.tracker.token(login, self.account(login)['handle'])).get('description')
        if why:
            lines += [why, '']
        lines += ['## The whole board', '']
        for x in tasks:
            who = 'the person' if x['who'] in (ME, '') else self.hooks.professions.get(x['who'], x['who'])
            wait = f', waits for {", ".join(str(num.get(i, i)) for i in x["open_after"])}' if x['open_after'] else ''
            lines.append(f'{x["n"]}. {x["title"]} ({who}, {"done" if x["done"] else "open"}{wait})'
                         + (' <- YOURS, NOW' if x['id'] == t['id'] else ''))
        lines += ['', f'## Your task: {t["n"]}. {t["title"]}', '']
        if t['detail']:
            lines += [t['detail'], '']
        for i in t['after']:
            x = by_id.get(i)
            note = next((c['text'] for c in reversed((x or {}).get('notes') or []) if c['by'] != ME), '')
            said = [c['text'] for c in (x or {}).get('notes') or [] if c['by'] == ME]
            if x and (note or said):
                lines += [f'## What task {x["n"]} ("{x["title"]}") left you', '', note[:RESULT_IN_BRIEF]]
                lines += [f'The person said: {s[:1000]}' for s in said[-3:]] + ['']
        if t['notes']:
            lines += ['## Written on your task so far', '']
            lines += [f'- **{"The person" if c["by"] == ME else "You or another profession"}:** {c["text"][:2000]}'
                      for c in t['notes'][-6:]] + ['']
        return '\n'.join(lines).strip()

    def wake(self, login):
        """Look at this person's goals now, on a thread of its own."""
        threading.Thread(target=self.tick, args=(login,), daemon=True).start()

    def tick(self, login):
        """One look at every running goal of one person. One at a time per
        person; a call that finds another at it asks it to look again."""
        with self._guard:
            if login in self._ticking:
                self._ticking[login] = True
                return
            self._ticking[login] = False
        try:
            while True:
                try:
                    self._look(login)
                except GoalError as e:
                    log.warning('goals: %s: %s', login, e)
                except Exception:           # noqa: BLE001 -- the next look tries again
                    log.exception('goals: looking at the goals of %s', login)
                with self._guard:
                    if not self._ticking[login]:
                        del self._ticking[login]
                        return
                    self._ticking[login] = False
        except BaseException:
            with self._guard:
                self._ticking.pop(login, None)
            raise

    def tick_all(self):
        for r in self._rows("SELECT DISTINCT username FROM goals WHERE state = 'running' UNION "
                            "SELECT DISTINCT username FROM goal_work WHERE status = 'working'"):
            self.tick(r['username'])

    def _look(self, login):
        # A goal lately finished too: one of its tasks may have been opened again.
        rows = self._rows("SELECT * FROM goals WHERE username = ? AND (state = 'running' OR project IN "
                          "(SELECT project FROM goal_work WHERE username = ? AND status = 'working') "
                          "OR (state = 'done' AND updated > ?)) ORDER BY updated",
                          (login, login, int(time.time()) - LATELY_S))
        if not rows:
            return
        tok, _acc, bots = self.ready(login)
        busy = False
        for g in rows:
            try:
                tasks = self.board(g, tok, bots)
            except GoalError as e:
                if getattr(e, 'status', 0) in (403, 404):      # deleted on the board
                    self._run('DELETE FROM goals WHERE project = ?', (g['project'],))
                    self._run('DELETE FROM goal_work WHERE project = ?', (g['project'],))
                    continue
                raise
            if any([self._settle(g, t, bots, login) for t in tasks]):
                tasks = self.board(g, tok, bots)
            busy = busy or any((t['work'] or {}).get('status') == 'working' for t in tasks)
            if g['state'] == 'done' and not all(t['done'] for t in tasks):
                self._state(g, 'running')
                g['state'] = 'running'
            if g['state'] == 'running':
                busy = self._advance(g, tasks, login, busy)

    def _settle(self, g, t, bots, login):
        """Put a finished commission's answer on its task. Whether it did."""
        w = t['work']
        if not w or w['status'] != 'working':
            return False
        out = self.hooks.outcome(w['commission'])
        if out and out['status'] in ('queued', 'running'):
            return False
        text = self.hooks.text
        if t['who'] not in bots:               # given to somebody else meanwhile: what came back is dropped
            self._run('DELETE FROM goal_work WHERE task = ?', (t['id'],))
            return True
        name, bot = self.hooks.professions[t['who']], bots[t['who']]['token']
        if out and out['status'] == 'done':
            body, status, said = parse_result(out['answer'])
            note = body or said
            if status == 'waiting' and said and said not in note:
                note = f'{note}\n\n**{said}**'
            self.tracker.call('POST', f'/tasks/{t["id"]}/comments?format=markdown', bot,
                              {'comment': self.hooks.link(note)[:60000] or '...'})
            if status == 'done':
                self.tracker.call('PATCH', f'/tasks/{t["id"]}', bot, {'done': True})
            self._work(t['id'], g['project'], login, status=status, question=said if status == 'waiting' else '')
            if status == 'done':
                self.hooks.say(login, g, text(login, 'goals.task_done', who=name, task=t['title']), body, False)
            else:
                self.hooks.say(login, g, text(login, 'goals.needs_you', who=name, task=t['title']), note, True)
            return True
        if out and out['status'] == 'cancelled':
            self._work(t['id'], g['project'], login, status='waiting', question=text(login, 'goals.stopped'))
            return True
        why = (out or {}).get('error') or 'it was lost'
        if w['tries'] < TRIES:
            self._work(t['id'], g['project'], login, status='again')
            return True
        self._work(t['id'], g['project'], login, status='failed', question=why)
        self.hooks.say(login, g, text(login, 'goals.failed', who=name, task=t['title']), why, True)
        return True

    def _advance(self, g, tasks, login, busy):
        """Hand over what is ready. Whether somebody is at work for this person:
        one task at a time each, so a goal never has the assistant to itself."""
        text = self.hooks.text
        if tasks and all(t['done'] for t in tasks):
            self._state(g, 'done')
            last = [f'- **{t["title"]}**' for t in tasks]
            self.hooks.say(login, g, text(login, 'goals.finished', goal=g['title']), '\n'.join(last), True)
            return busy
        for t in tasks:
            if t['done'] or t['open_after']:
                continue
            w = t['work'] or {}
            if t['who'] in (ME, ''):
                if w.get('status') != 'yours':
                    self._work(t['id'], g['project'], login, status='yours')
                    self.hooks.say(login, g, text(login, 'goals.your_turn', task=t['title']), t['detail'], True)
                continue
            said = max([c['id'] for c in t['notes'] if c['by'] == ME], default=0)
            if w.get('status') in ('waiting', 'failed', 'done') and said <= (w.get('seen') or 0):
                if w['status'] == 'done':      # opened again, without a word on what is wrong with it
                    self._work(t['id'], g['project'], login, status='waiting', question=text(login, 'goals.reopened'))
                    self.hooks.say(login, g, text(login, 'goals.your_turn', task=t['title']),
                                   text(login, 'goals.reopened'), True)
                continue                       # nothing new from the person
            if w.get('status') == 'working' or busy or not self.hooks.may_spend(login):
                continue
            again = w.get('status') == 'again'
            did = self.hooks.enqueue(login, t['who'], self.brief(g, t, tasks, login), t['id'])
            self._work(t['id'], g['project'], login, status='working', commission=did, question='', seen=said,
                       tries=(w.get('tries') or 0) + 1 if again else 1)
            busy = True
        return busy

    def worker_goal(self, login):
        """The goal whose task is being worked on for this person right now, and by whom."""
        rows = self._rows("SELECT project, task, commission FROM goal_work WHERE username = ? AND status = 'working' "
                          'ORDER BY updated DESC LIMIT 1', (login,))
        return rows[0] if rows else None


WORKER_RULES = '''[A task of a goal]
You are one of several professions in this house working towards one goal for the same person. The
board below says what the goal is, who does what, and what the tasks before yours delivered: use it,
and do not redo it.

- **Do your task and only your task**, as you always work. Deliver the piece: a file made with your
  skills, its download link exactly as the tool printed it.
- What you write is put on the task and is all the next profession gets from you. Write the
  decisions, the measurements and the figures they need, not how you got there.
- **Never do on your own** anything that spends money, writes to somebody, signs or files something,
  deletes, or changes something in the house. Prepare it, and leave the last step to the person.
- If the goal is missing a task, add it: {"skill": "goals", "action": "add", "task": {"title": "...",
  "who": "...", "detail": "...", "after": [numbers]}}. Do not delegate.
- Don't greet anybody. Answer in the person's language.

**The last line of your answer is one of these two, exactly like this, in English:**
RESULT: done
RESULT: needs you - <in the person's language: the one thing you need from them>

`needs you` is for a decision only they can take, a measurement only they can make, or a step that
is theirs. A reasonable assumption you wrote down is not a reason to stop.
'''
