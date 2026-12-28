"""Projects of the professions that draw: the Architect and the Designer.

A conversation with one of them is a project. It has a folder of its own in the
person's files, and a repository of its own on the house's git server
(deploy/units/git-server, Forgejo), which only this portal talks to. After every
answer what changed in the folder is saved there as one version, named with what
the person asked for. So a drawing keeps its name and still has a past: the
canvas goes back to any version, and puts it back if that was the good one.

Nobody has to remember to save, the model least of all: it writes files, and the
portal compares them with the repository. What the person changes in the folder
by hand is a version too.

The folder is what people see and edit; the repository is only ever written from
it. With the git server off, a project is just its folder.

Nothing here imports the portal: app.py hands over what it needs (`Hooks`), and
test_designs.py hands over a folder on disk.
"""
import base64
import hashlib
import logging
import re
import sqlite3
import threading
import time
import unicodedata
from datetime import datetime, timezone
from urllib.parse import quote

import requests

log = logging.getLogger('designs')

FOLDER = 'projects'                  # inside the person's alfred/ folder
FILE_MAX = 60 * 1024 * 1024          # one file; a bigger one stays in the folder, unversioned
TRASH = f'{FOLDER}/.trash'           # what was deleted, until it is deleted for good
FILES_MAX = 400
SAVE_BYTES = 90 * 1024 * 1024        # one save sends at most this much
BRANCH = 'main'
SKIP = re.compile(r'(^|/)(\.|~\$|thumbs\.db$|desktop\.ini$)|\.(tmp|part|crdownload)$', re.I)


class DesignError(Exception):
    """Something to say to whoever asked, in one line."""


class GitDown(DesignError):
    pass


def slug_of(text, fallback='project'):
    """A folder's name out of the first thing somebody asked for."""
    text = re.sub(r'[*_`#>\[\]()]|https?://\S+', ' ', str(text or ''))
    plain = unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode().lower()
    out = ''
    for word in re.findall(r'[a-z0-9]+', plain):
        if len(out) + len(word) + 1 > 40:
            break
        out = f'{out}-{word}' if out else word
    return out or fallback


def blob_sha(data):
    """What git calls this content: the way to ask "is it the same?"."""
    return hashlib.sha1(b'blob %d\0' % len(data) + data, usedforsecurity=False).hexdigest()


def clean_path(path):
    """A path inside a project, or None. It comes from a page."""
    path = str(path or '').replace('\\', '/').strip('/')
    parts = path.split('/')
    if not path or len(path) > 300 or any(p in ('', '.', '..') for p in parts) \
            or any(ord(c) < 32 or c == '\x7f' for c in path) or SKIP.search(path):
        return None
    return path


class Git:
    """Forgejo's API, as the house's one account."""

    def __init__(self, url, password, http=None):
        self.url, self.auth, self.http = url.rstrip('/'), ('house', password), http or requests

    def call(self, method, path, body=None, params=None, timeout=60, raw=False, missing=None):
        try:
            r = self.http.request(method, f'{self.url}/api/v1{path}', json=body, params=params,
                                  auth=self.auth, timeout=(5, timeout))
        except requests.RequestException as e:
            raise GitDown(f'the git server is not answering ({type(e).__name__})') from e
        if r.status_code == 404 and method == 'GET':
            return missing
        if r.status_code >= 500:
            raise GitDown(f'the git server answered HTTP {r.status_code}')
        if not r.ok:
            try:
                why = r.json().get('message')
            except ValueError:
                why = ''
            err = DesignError(f'the git server refused: {why or r.status_code}')
            err.status = r.status_code
            raise err
        return r.content if raw else (r.json() if r.content else None)

    def make(self, owner, repo, about=''):
        """The person's space and the project's repository; both may exist."""
        for path, body in (('/orgs', {'username': owner, 'visibility': 'private'}),
                           (f'/orgs/{owner}/repos', {'name': repo, 'private': True, 'auto_init': False,
                                                     'default_branch': BRANCH, 'description': about[:250]})):
            try:
                self.call('POST', path, body)
            except DesignError as e:
                if getattr(e, 'status', None) not in (409, 422):
                    raise

    def tree(self, owner, repo):
        """{path: sha} of the newest version."""
        out, page = {}, 1
        while page < 20:
            try:
                got = self.call('GET', f'/repos/{owner}/{repo}/git/trees/{BRANCH}',
                                params={'recursive': 'true', 'page': page, 'per_page': 1000}) or {}
            except DesignError as e:
                if getattr(e, 'status', None) in (400, 409):      # nothing saved in it yet
                    return {}
                raise
            for e in got.get('tree') or ():
                if e.get('type') == 'blob':
                    out[e['path']] = e['sha']
            if not got.get('truncated'):
                break
            page += 1
        return out

    def save(self, owner, repo, files, message, who, when=None):
        """One version. *files*: (operation, path, data, sha it replaces)."""
        ops = []
        for op, path, data, sha in files:
            f = {'operation': op, 'path': path}
            if data is not None:
                f['content'] = base64.b64encode(data).decode()
            if sha:
                f['sha'] = sha
            ops.append(f)
        author = {'name': who, 'email': 'house@localhost.invalid'}
        stamp = datetime.fromtimestamp(when or time.time(), timezone.utc).isoformat(timespec='seconds')
        got = self.call('POST', f'/repos/{owner}/{repo}/contents', {
            'branch': BRANCH, 'message': message, 'files': ops, 'author': author, 'committer': author,
            'dates': {'author': stamp, 'committer': stamp}}, timeout=180)
        return ((got or {}).get('commit') or {}).get('sha') or ''

    def versions(self, owner, repo, path=None, limit=50):
        params = {'sha': BRANCH, 'limit': limit, 'stat': 'false', 'verification': 'false', 'files': 'false'}
        if path:
            params['path'] = path
        try:
            return self.call('GET', f'/repos/{owner}/{repo}/commits', params=params) or []
        except DesignError as e:
            if getattr(e, 'status', None) in (400, 409):          # nothing saved in it yet
                return []
            raise

    def read(self, owner, repo, path, rev):
        return self.call('GET', f'/repos/{owner}/{repo}/raw/{quote(path)}', params={'ref': rev}, raw=True)

    def delete(self, owner, repo):
        """The repository, past and all. One that is not there is deleted."""
        try:
            self.call('DELETE', f'/repos/{owner}/{repo}')
        except DesignError as e:
            if getattr(e, 'status', None) != 404:
                raise


class Hooks:
    """What the portal lends. A path is relative to the person's alfred/ folder."""

    def __init__(self, listing, read, write, asked, linked, copy=None, move=None, remove=None):
        self.listing = listing       # (login, folder) -> [(path in it, size, mtime)], [] when there is none
        self.read = read             # (login, path) -> bytes
        self.write = write           # (login, path, bytes)
        self.asked = asked           # (login, space, conv) -> (the first thing asked, the last)
        # (login, space, conv, known) -> [(path, size, mtime)]: what the answers
        # link to and what is *known* from before, as far as it is still there.
        self.linked = linked
        self.copy = copy             # (login, path, path): one file
        self.move = move             # (login, folder, folder): nothing when the first is not there
        self.remove = remove         # (login, folder), with everything in it


class Designs:
    def __init__(self, db_path, hooks, git=None):
        self.db_path, self.hooks, self.git = db_path, hooks, git
        self._locks, self._guard = {}, threading.Lock()

    def _conn(self):
        conn = sqlite3.connect(self.db_path, timeout=20)
        conn.row_factory = sqlite3.Row
        return conn

    def init_db(self):
        conn = self._conn()
        try:
            conn.executescript('''
                CREATE TABLE IF NOT EXISTS design_projects (
                    username TEXT NOT NULL,          -- login id
                    space TEXT NOT NULL,
                    conv INTEGER NOT NULL,           -- the conversation that is the project
                    slug TEXT NOT NULL,              -- its folder and its repository
                    created INTEGER NOT NULL,
                    saved INTEGER NOT NULL DEFAULT 0,    -- when its last version was
                    versions INTEGER NOT NULL DEFAULT 0,
                    files INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (username, space, conv));
                CREATE UNIQUE INDEX IF NOT EXISTS design_slug ON design_projects(username, slug);
                -- What each file was when last looked at, so a file nobody
                -- touched is not read again over the network.
                CREATE TABLE IF NOT EXISTS design_files (
                    username TEXT NOT NULL, slug TEXT NOT NULL, path TEXT NOT NULL,
                    source TEXT NOT NULL, size INTEGER NOT NULL, mtime REAL NOT NULL, sha TEXT NOT NULL,
                    PRIMARY KEY (username, slug, path));
            ''')
            had = {r['name'] for r in conn.execute('PRAGMA table_info(design_projects)')}
            for col, kind in (('deleted', 'INTEGER NOT NULL DEFAULT 0'),   # when; its name stays taken
                              ('forked', "TEXT NOT NULL DEFAULT ''")):     # the project it is a copy of
                if col not in had:
                    conn.execute(f'ALTER TABLE design_projects ADD COLUMN {col} {kind}')
            conn.commit()
        finally:
            conn.close()

    def _all(self, sql, args=()):
        conn = self._conn()
        try:
            return [dict(r) for r in conn.execute(sql, args)]
        finally:
            conn.close()

    def _do(self, *steps):
        conn = self._conn()
        try:
            for sql, args in steps:
                conn.execute(sql, args)
            conn.commit()
        finally:
            conn.close()

    # --- which project ---
    def of(self, username, space, conv, deleted=False):
        try:
            conv = int(conv or 0)
        except (TypeError, ValueError):
            return None
        rows = self._all('SELECT * FROM design_projects WHERE username=? AND space=? AND conv=? '
                         f'AND deleted{">" if deleted else "="}0', (username, space, conv)) if conv else []
        return rows[0] if rows else None

    def list(self, username, space):
        return self._all('SELECT * FROM design_projects WHERE username=? AND space=? AND deleted=0 ORDER BY created DESC',
                         (username, space))

    def ensure(self, username, space, conv, asked=''):
        """The conversation's project, made on its first message."""
        had = self.of(username, space, conv)
        if had or not conv or self.of(username, space, conv, deleted=True):
            return had
        return self._claim(username, space, conv, slug_of(self.hooks.asked(username, space, conv)[0] or asked, space))

    def _claim(self, username, space, conv, base, forked=''):
        """A project under the first name that is free."""
        for n in range(1, 200):
            slug = base if n == 1 else f'{base}-{n}'
            # A folder somebody made by hand keeps its files to itself.
            if self.hooks.listing(username, f'{FOLDER}/{slug}'):
                continue
            try:
                self._do(('INSERT INTO design_projects (username, space, conv, slug, created, forked) VALUES (?,?,?,?,?,?)',
                          (username, space, int(conv), slug, int(time.time()), forked)))
                break
            except sqlite3.IntegrityError:
                if (had := self.of(username, space, conv)):
                    return had                  # another message of the same conversation got here first
        return self.of(username, space, conv)

    @staticmethod
    def owner(username):
        return 'person-' + re.sub(r'[^a-z0-9]', '-', username.lower())

    def folder(self, project):
        return f"{FOLDER}/{project['slug']}"

    # --- saving ---
    def _lock(self, project):
        with self._guard:
            return self._locks.setdefault((project['username'], project['slug']), threading.Lock())

    def _present(self, p, known=()):
        """{path in the repository: (path in alfred/, size, mtime)}: the folder,
        and what the answers delivered from elsewhere (a program that keeps its
        drawings in a folder of its own)."""
        home, out = self.folder(p), {}
        for path, size, mtime in self.hooks.listing(p['username'], home):
            if clean_path(path):
                out[path] = (f'{home}/{path}', size, mtime)
        for src, size, mtime in self.hooks.linked(p['username'], p['space'], p['conv'], known):
            if src.startswith(home + '/') or src.startswith(FOLDER + '/'):
                continue
            path = clean_path(src.rsplit('/', 1)[-1])
            if path and path not in out:
                out[path] = (src, size, mtime)
        return dict(sorted(out.items())[:FILES_MAX])

    def save(self, project, message=None, who='Alfred'):
        """Everything that changed, as one version. The version, '' when nothing
        did, None when this house keeps none."""
        if not self.git:
            return None
        with self._lock(project):
            p = self.of(project['username'], project['space'], project['conv'])
            if not p:
                return ''
            owner, repo = self.owner(p['username']), p['slug']
            known = {r['path']: r for r in self._all(
                'SELECT * FROM design_files WHERE username=? AND slug=?', (p['username'], repo))}
            home = self.folder(p) + '/'
            here = self._present(p, [k['source'] for k in known.values() if not k['source'].startswith(home)])
            shas, data = {}, {}
            room = SAVE_BYTES
            for path, (src, size, mtime) in here.items():
                k = known.get(path)
                if k and (k['source'], k['size'], k['mtime']) == (src, size, mtime):
                    shas[path] = k['sha']
                elif size <= FILE_MAX and room > 0:
                    data[path] = self.hooks.read(p['username'], src)
                    shas[path] = blob_sha(data[path])
                    room -= size
            if not data and set(known) == set(here):
                return ''
            if not known:
                self.git.make(owner, repo, p['space'])
            there, ops = self.git.tree(owner, repo), []
            for path, body in data.items():
                if there.get(path) != shas[path]:
                    ops.append(('update' if path in there else 'create', path, body, there.get(path)))
            for path, sha in there.items():
                # Gone from the folder: gone from the newest version, not from the past.
                if path not in here and path in known:
                    ops.append(('delete', path, None, sha))
            rev = ''
            if ops:
                asked = self.hooks.asked(p['username'], p['space'], p['conv'])[1]
                rev = self.git.save(owner, repo, ops, self._message(message or asked, ops), who)
            gone = [k for k in known if k not in here]
            self._do(*[('DELETE FROM design_files WHERE username=? AND slug=? AND path=?', (p['username'], repo, k)) for k in gone],
                     *[('INSERT OR REPLACE INTO design_files VALUES (?,?,?,?,?,?,?)',
                        (p['username'], repo, path, *here[path], shas[path])) for path in shas],
                     ('UPDATE design_projects SET versions = versions + ?, files = ?, saved = CASE WHEN ? THEN ? ELSE saved END '
                      'WHERE username=? AND slug=?',
                      (1 if rev else 0, len(there) + sum((o[0] == 'create') - (o[0] == 'delete') for o in ops), bool(rev), int(time.time()), p['username'], repo)))
            return rev

    # --- copying, deleting ---
    def fork(self, project, conv):
        """A copy of what it holds now, as the project of *conv*: files of its
        own, and a past that starts here. Nothing is left of it if it fails."""
        with self._lock(project):
            home = self.folder(project) + '/'
            away = [r['source'] for r in self._all('SELECT source FROM design_files WHERE username=? AND slug=?',
                                                   (project['username'], project['slug']))
                    if not r['source'].startswith(home)]
            here = self._present(project, away)
            new = self._claim(project['username'], project['space'], conv,
                              re.sub(r'-\d{1,2}$', '', project['slug']), forked=project['slug'])
            if not new:
                raise DesignError('no name is free for the copy')
            try:
                for path, (src, _size, _mtime) in here.items():
                    self.hooks.copy(project['username'], src, f'{self.folder(new)}/{path}')
            except Exception:
                self.drop(new)
                raise
        return new

    def drop(self, project):
        """A project nobody has seen yet, undone."""
        try:
            self.hooks.remove(project['username'], self.folder(project))
        except Exception as e:                              # noqa: BLE001 -- the first error is the one to tell
            log.warning('%s: what was copied is still there: %s', project['slug'], e)
        self._forget(project)

    def _forget(self, project):
        who = (project['username'], project['slug'])
        self._do(('DELETE FROM design_files WHERE username=? AND slug=?', who),
                 ('DELETE FROM design_projects WHERE username=? AND slug=?', who))

    def _mark(self, project, when):
        self._do(('UPDATE design_projects SET deleted=? WHERE username=? AND slug=?',
                  (when, project['username'], project['slug'])))

    def _trash(self, project):
        return f"{TRASH}/{project['slug']}"

    def bin(self, project):
        """Out of sight, whole: the folder is moved, the repository stays."""
        with self._lock(project):
            self._mark(project, int(time.time()))
            try:
                self.hooks.move(project['username'], self.folder(project), self._trash(project))
            except Exception:
                self._mark(project, 0)
                raise

    def unbin(self, project):
        with self._lock(project):
            self.hooks.move(project['username'], self._trash(project), self.folder(project))
            self._mark(project, 0)

    def destroy(self, project):
        """One that was binned, for good. Safe to do again if it stopped half way."""
        with self._lock(project):
            if self.git:
                self.git.delete(self.owner(project['username']), project['slug'])
            self.hooks.remove(project['username'], self._trash(project))
            self._forget(project)

    @staticmethod
    def _message(asked, ops):
        first = re.sub(r'\s+', ' ', str(asked or '')).strip()
        first = first[:117] + '…' if len(first) > 118 else first
        names = ', '.join(o[1] for o in ops[:12]) + (' …' if len(ops) > 12 else '')
        return f"{first or 'Files changed'}\n\n{names}"

    # --- looking back ---
    def files(self, project):
        """What it holds, newest first: as last saved, or straight from the
        folder when nothing is."""
        if self.git:
            rows = self._all('SELECT path, source, size, mtime FROM design_files WHERE username=? AND slug=?',
                             (project['username'], project['slug']))
        else:
            rows = [{'path': k, 'source': v[0], 'size': v[1], 'mtime': v[2]} for k, v in self._present(project).items()]
        return sorted(rows, key=lambda r: -r['mtime'])

    def path_of(self, project, source):
        """The file of the project that a path in the alfred/ folder is."""
        home = self.folder(project) + '/'
        if source.startswith(home):
            return clean_path(source[len(home):])
        rows = self._all('SELECT path FROM design_files WHERE username=? AND slug=? AND source=?',
                         (project['username'], project['slug'], source))
        return rows[0]['path'] if rows else None

    def versions(self, project, path):
        path = clean_path(path)
        if not self.git or not path:
            return []
        return [{'rev': c['sha'], 'what': (c['commit']['message'] or '').split('\n', 1)[0],
                 'when': c['commit']['author']['date']}
                for c in self.git.versions(self.owner(project['username']), project['slug'], path)]

    def file(self, project, path, rev):
        path = clean_path(path)
        if not self.git or not path or not re.fullmatch(r'[0-9a-f]{40}', str(rev or '')):
            return None
        return self.git.read(self.owner(project['username']), project['slug'], path, rev)

    def restore(self, project, path, rev, message):
        """An older version of a file, put back where the file is now."""
        body = self.file(project, path, rev)
        if body is None:
            raise DesignError('that version is not there')
        path = clean_path(path)
        rows = self._all('SELECT source FROM design_files WHERE username=? AND slug=? AND path=?',
                         (project['username'], project['slug'], path))
        self.hooks.write(project['username'], rows[0]['source'] if rows else f'{self.folder(project)}/{path}', body)
        return self.save(project, message)

    # --- what the profession is told ---
    def told(self, project, share):
        """The project, for the profession. The same words all conversation
        long: it is resent every turn, and a change in it costs a new reading."""
        where = f"{share}/{self.folder(project)}"
        keeps = ('The house saves a version after every answer, so **change a file under the same '
                 'name**: no `-v2`, no copies. The person sees the versions on the canvas and can go back.'
                 if self.git else 'Change a file under the same name.')
        copied = (f"It began as a copy of the project `{project['forked']}`: a file you remember in "
                  f"`{share}/{FOLDER}/{project['forked']}/` is now in its own folder, under the same name. That other "
                  "project goes on by itself: change nothing in it.\n\n") if project.get('forked') else ''
        return (f"## This conversation is a project: {project['slug']}\n\n{copied}"
                f"Its folder is `{where}/`, for its files only. Save there everything you make for it "
                f"(`file-share`, `remote_path` `{where}/<name>`), the sources with the result: what was "
                f"drawn, the data it was drawn from, the CAD file. A program that keeps its files in a folder "
                f"of its own goes on using it; what you link to in an answer is saved too. The `floor-plan` "
                f'program takes `"folder": "{where}"` in every call, and numbers its sheets itself.\n\n{keeps}\n\n'
                'Coming back to it after a while, list the folder and open what is there before you '
                'draw anything again: the files are the truth, not what you remember of them.')
