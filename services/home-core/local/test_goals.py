"""Goals: who works on what, in which order, and what stops for the person.

Run: python local/test_goals.py                      (no board needed: one in memory)
     python local/test_goals.py http://127.0.0.1:PORT    the same against an empty Vikunja

Invented family: Tomi (999000111) wants a kitchen.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import goals as G  # noqa: E402

LOGIN, OTHER = '999000111', '999000222'
failures = []


def check(what, ok, extra=''):
    print(('  PASS  ' if ok else '  FAIL  ') + what + ('' if ok else f'  <- {extra!r}'))
    if not ok:
        failures.append(what)


class Board(G.Tracker):
    """The part of Vikunja goals.py uses, in memory."""

    def __init__(self):
        super().__init__('http://board')
        self.users, self.projects, self.tasks, self.tokens, self.n = {}, {}, {}, {}, 0
        self.down = False

    def _id(self):
        self.n += 1
        return self.n

    class _R:
        def __init__(self, ok):
            self.ok, self.status_code = ok, 200 if ok else 403

    def login(self, login, handle):
        return self._R(self.users.get(handle, {}).get('password') == self.password(login))

    def register(self, login, handle):
        if handle in self.users:
            return self._R(False)
        self.users[handle] = {'id': self._id(), 'username': handle, 'password': self.password(login)}
        return self._R(True)

    def token(self, login, handle, lasting=120):
        if self.down:
            raise G.TrackerDown('down')
        import base64
        import json
        uid = self.users[handle]['id']
        tok = 'h.' + base64.urlsafe_b64encode(json.dumps({'id': uid, 'exp': 9e9}).encode()).decode().rstrip('=') + '.s'
        self.tokens[tok] = uid
        return tok

    def raw(self, method, path, token=None, body=None, timeout=20):
        if method == 'DELETE':
            self.projects.pop(int(path.split('/')[2]), None)
        return self._R(True)

    def pages(self, path, token):
        if path == '/user/bots' or path.endswith('/views'):
            return []
        project = int(path.split('/')[2])
        if project not in self.projects:
            e = G.GoalError('gone')
            e.status = 404
            raise e
        return [{**t, 'related_tasks': {'blocked': [self.tasks[i] for i in t['_after']]}}
                for t in self.tasks.values() if t['_project'] == project]

    def call(self, method, path, token=None, body=None):
        if self.down:
            raise G.TrackerDown('down')
        who, bits = self.tokens.get(token), path.split('?')[0].strip('/').split('/')
        if path == '/projects' or path.startswith('/projects?'):
            pid = self._id()
            self.projects[pid] = {'id': pid, **body}
            return self.projects[pid]
        if bits[0] == 'projects' and len(bits) == 2:
            self.projects[int(bits[1])].update(body or {})
            return self.projects[int(bits[1])]
        if bits[-1] == 'tasks':
            tid = self._id()
            mine = [t for t in self.tasks.values() if t['_project'] == int(bits[1])]
            self.tasks[tid] = {'id': tid, 'index': len(mine) + 1, 'title': body['title'], '_project': int(bits[1]),
                               'description': body.get('description', ''), 'done': False, 'assignees': [],
                               'comments': [], '_after': [], '_by': who}
            return self.tasks[tid]
        if path == '/user/bots':
            uid = self._id()
            self.users[body['username']] = {'id': uid, **body}
            return {'id': uid}
        if path == '/routes':
            return {k: {p: {} for p in v} for k, v in G.BOT_CAN.items()}
        if path == '/tokens':
            tok = f'tk_{self._id()}'
            self.tokens[tok] = body['owner_id']
            return {'token': tok}
        if bits[0] == 'tasks':
            t = self.tasks[int(bits[1])]
            if bits[-1] == 'assignees':
                t['assignees'].append({'id': body['user_id']})
            elif bits[-1] == 'relations':
                t['_after'].append(body['other_task_id'])
            elif bits[-1] == 'comments':
                t['comments'].append({'id': self._id(), 'comment': body['comment'], 'author': {'id': who}})
            else:
                t.update(body)
            return t
        return {}


live = sys.argv[1] if len(sys.argv) > 1 else ''
board = G.Tracker(live) if live else Board()
said, queue, money = [], {}, {'ok': True}


def enqueue(login, space, brief, task):
    did = f'dlg-{len(queue) + 1}'
    queue[did] = {'login': login, 'space': space, 'brief': brief, 'task': task, 'status': 'running',
                  'answer': '', 'error': ''}
    return did


def finish(did, answer='', error='', status=None):
    queue[did].update(status=status or ('done' if answer else 'error'), answer=answer, error=error)


hooks = G.Hooks(
    professions={'alfred': 'Alfred', 'architect': 'Architect', 'legal': 'Legal', 'designer': 'Designer'},
    name_of=lambda u: 'Tomi' if u == LOGIN else 'Mora', handle_of=lambda u: 'tomi',   # both ask for the same name
    language_of=lambda u: 'es', timezone='Etc/UTC',
    say=lambda login, g, head, text, push: said.append((login, head, text, push)),
    text=lambda login, key, **p: f'{key} {" ".join(str(v) for v in p.values())}', may_spend=lambda u: money['ok'],
    enqueue=enqueue, outcome=lambda d: queue.get(d), link=lambda t: t.replace('download:', '/chat/download/'))
goals = G.Goals(board, os.path.join(tempfile.mkdtemp(prefix='goals-'), 'goals.db'), hooks)
goals.init_db()
goals.wake = lambda login: None         # looked at by hand here, not on a thread
last = lambda: list(queue)[-1]          # noqa: E731


def refused(fn, *a, **k):
    try:
        fn(*a, **k)
    except G.GoalError as e:
        return str(e)
    return ''


print('a goal is a draft until the person says go')
PLAN = [{'title': 'Plano', 'who': 'architect', 'detail': 'Con isla'},
        {'title': 'Elegir cubierta', 'who': 'me'},
        {'title': 'Contrato', 'who': 'legal', 'after': [1, 2], 'due': '2027-03-15'}]
g = goals.create(LOGIN, 'Renovar la cocina', 'Que entre una isla', PLAN, day='2026-01-02', conv=7)
check('three tasks, in order', [t['title'] for t in g['tasks']] == ['Plano', 'Elegir cubierta', 'Contrato'], g)
check('each with its owner', [t['who'] for t in g['tasks']] == ['architect', 'me', 'legal'], g)
check('the third waits for the other two', g['tasks'][2].get('after') == [1, 2], g['tasks'][2])
goals.tick(LOGIN)
check('and nobody works on it yet', not queue and not said, (queue, said))

print('\nwhat is refused, before anything is made')
check('a profession that does not exist', 'nobody here' in refused(goals.create, LOGIN, 'X', '', [{'title': 'a', 'who': 'plumber'}]))
check('waiting for a later task', 'before it' in refused(goals.create, LOGIN, 'X', '', [{'title': 'a', 'after': [2]}, 'b']))
check('a goal with no tasks', 'tasks' in refused(goals.create, LOGIN, 'X'))
check('too many tasks', 'at most' in refused(goals.create, LOGIN, 'X', '', ['t'] * 40))
check('the same goal twice', 'already' in refused(goals.create, LOGIN, 'Renovar la cocina', '', PLAN))
check('no goal was left behind', len(goals.list(LOGIN)['goals']) == 1, goals.list(LOGIN))

print('\ngo: what is ready is handed over, what is the person\'s is said once')
goals.start(LOGIN, 'cocina', '2026-01-02', 7, '')
goals.tick(LOGIN)
goals.tick(LOGIN)
check('the Architect has the plan, and nobody has the contract', [q['space'] for q in queue.values()] == ['architect'], queue)
check('the person hears of their own task, once',
      [h for _l, h, _t, p in said if p] == ['goals.your_turn Elegir cubierta'], said)
brief = queue[last()]['brief']
check('the brief has the goal, its why and the board',
      all(x in brief for x in ('Renovar la cocina', 'Que entre una isla', 'Contrato', 'Con isla')), brief)

print('\na finished task is signed by whoever did it, and frees the next')
finish(last(), 'Isla de 1,40 m.\n[plano.pdf](download:tomi/alfred/plano.pdf)\n\nRESULT: done')
goals.tick(LOGIN)
b = goals.show(LOGIN)
check('done, with its result and the link made absolute',
      b['tasks'][0]['state'] == 'done' and '/chat/download/tomi' in b['tasks'][0]['result'], b['tasks'][0])
check('RESULT is not part of what people read', 'RESULT' not in b['tasks'][0]['result'], b['tasks'][0])
check('said, without ringing', said[-1][1].startswith('goals.task_done') and not said[-1][3], said[-1])
check('the contract still waits for the person', len(queue) == 1, queue)
goals.answer(LOGIN, 'cocina', 2, 'Cuarzo blanco')
goals.done(LOGIN, 'cocina', 2)
goals.tick(LOGIN)
check('now Legal has it', queue[last()]['space'] == 'legal', queue)
check('with what the Architect left and what the person said',
      'Isla de 1,40 m' in queue[last()]['brief'] and 'Cuarzo blanco' in queue[last()]['brief'], queue[last()]['brief'])

print('\na profession that needs the person stops, and goes on when they answer')
finish(last(), 'Borrador listo.\n\n**RESULT: needs you** - ¿Pago en cuotas?')
goals.tick(LOGIN)
t3 = goals.show(LOGIN)['tasks'][2]
check('it waits, with its question', t3['state'] == 'waiting for the person' and t3['question'] == '¿Pago en cuotas?', t3)
check('and the person is told', said[-1][1].startswith('goals.needs_you') and said[-1][3], said[-1])
n = len(queue)
goals.tick(LOGIN)
check('looking again does not start it again', len(queue) == n, queue)
goals.answer(LOGIN, 'cocina', 3, 'En tres cuotas')
goals.tick(LOGIN)
check('an answer does', len(queue) == n + 1 and 'En tres cuotas' in queue[last()]['brief'], queue[last()]['brief'])

print('\na profession may add a task; the goal does not end before it is done')
goals.add(LOGIN, 'cocina', {'title': 'Lámina', 'who': 'designer', 'after': [3]}, by='legal')
finish(last(), 'Firmable.\nRESULT: done')
goals.tick(LOGIN)
check('it is handed over next', queue[last()]['space'] == 'designer', queue)

print('\na turn that breaks is tried once more, then said')
finish(last(), error='it broke')
goals.tick(LOGIN)
check('tried again', queue[last()]['status'] == 'running' and queue[last()]['space'] == 'designer', queue)
n = len(queue)
finish(last(), error='it broke')
goals.tick(LOGIN)
goals.tick(LOGIN)
check('and then left to the person', len(queue) == n and said[-1][1].startswith('goals.failed'), said[-1])
goals.answer(LOGIN, 'cocina', 4, 'Prueba de nuevo')
money['ok'] = False
goals.tick(LOGIN)
check('nothing starts while the spending limit holds', len(queue) == n, queue)
money['ok'] = True
goals.pause(LOGIN, 'cocina')
goals.tick(LOGIN)
check('nor while it is paused', len(queue) == n, queue)
goals.start(LOGIN, 'cocina')
goals.tick(LOGIN)
goals.pause(LOGIN, 'cocina')
finish(last(), 'Hecho.\nRESULT: done')
goals.tick(LOGIN)
check('what was being done when it was paused is kept', goals.show(LOGIN)['tasks'][3]['state'] == 'done', goals.show(LOGIN))
goals.start(LOGIN, 'cocina')
goals.tick(LOGIN)
check('all done: the goal is over, and said', goals.show(LOGIN, 'cocina')['state'] == 'done'
      and said[-1][1].startswith('goals.finished'), said[-1])


print('\nopening a finished task again asks what is wrong, and an answer sets it going')
tok, _a, _b = goals.ready(LOGIN)
first = goals.board(goals._rows("SELECT * FROM goals WHERE title = 'Renovar la cocina'")[0], tok, _b)[0]
board.call('PATCH', f"/tasks/{first['id']}", tok, {'done': False})
goals.tick(LOGIN)
check('a finished goal goes on', goals.show(LOGIN, 'cocina')['state'] == 'running')
n = len(queue)
goals.tick(LOGIN)
check('it asks, once', len(queue) == n and [x[2] for x in said].count('goals.reopened ') == 1, said[-2:])
goals.answer(LOGIN, 'cocina', 1, 'La isla más chica')
goals.tick(LOGIN)
check('and does it again with the answer', len(queue) == n + 1 and 'más chica' in queue[last()]['brief'], queue)
finish(last(), 'Isla de 1,20.\nRESULT: done')
goals.tick(LOGIN)

print('\none person is not another')
check('somebody else sees no goals', goals.list(OTHER) == {'goals': []})
check('and cannot open this one', 'no goals' in refused(goals.show, OTHER, 'cocina'))
goals.create(OTHER, 'Huerto', '', ['Comprar tierra'])
check('a goal not wanted any more is dropped, and only that one',
      goals.drop(OTHER, 'huerto')['state'] == 'dropped' and goals.list(OTHER) == {'goals': []}
      and len(goals.list(LOGIN)['goals']) == 1, goals.list(LOGIN))
acc = {r['username']: r['handle'] for r in goals._rows('SELECT * FROM goal_accounts')}
check('two people with one name have two accounts', acc[LOGIN] != acc[OTHER], acc)

print('\nwhat counts as finished')
for text, want in (('a\nRESULT: done', 'done'), ('a\n**RESULT: done**', 'done'), ('a\nResult: DONE.', 'done'),
                   ('a', 'waiting'), ('RESULT: done\nb\nc\nd\ne\nf\ng', 'waiting'),
                   ('a\nRESULT: needs you - x', 'waiting'), ('', 'waiting')):
    check(f'{text!r} -> {want}', G.parse_result(text)[1] == want, G.parse_result(text))
check('the question may run on', G.parse_result('a\nRESULT: needs you - x\ny')[2] == 'x y', G.parse_result('a\nRESULT: needs you - x\ny'))

if not live:
    print('\nthe board not answering is an error in words, and nothing is lost')
    board.down = True
    check('said', 'down' in refused(goals.show, LOGIN, 'cocina'))
    goals.tick(LOGIN)
    board.down = False
    check('and it is all there after', goals.show(LOGIN, 'cocina')['of'] == 4)

print(f'\n{len(failures)} FAILED: {failures}' if failures else '\nall good')
sys.exit(1 if failures else 0)
