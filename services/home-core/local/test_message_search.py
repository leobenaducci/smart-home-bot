"""The passage index: how messages are cut, who sees them, and what is found.

    python test_message_search.py

Invented people; the embedding model is a stand-in that knows three topics.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import message_search as M  # noqa: E402

failures = []


def check(label, cond, detail=''):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


TOPICS = (('plomero', 'cañer', 'fuga'), ('gasto común', 'expensas'), ('cumple', 'torta'))


def embed(texts):
    return [[1.0 if any(w in t.lower() for w in ws) else 0.0 for ws in TOPICS] + [0.05] for t in texts]


path = os.path.join(tempfile.mkdtemp(), 's.db')
db = M.connect(path)
T = 1_800_000_000
log = {'tomi': [
    (1, 'g1', 'Edificio', 'Mora', 'Hola a todos', T),
    (2, 'g1', 'Edificio', 'Mora', 'subió el gasto común, son 80 lucas', T + 60),
    (3, 'p1', 'Juana', 'Juana', 'la torta la llevo yo', T + 70),
    (4, 'g1', 'Edificio', 'You', '[image]', T + 80),
    (5, 'g1', 'Edificio', 'You', 'uf, ok', T + 120),
    (6, 'g1', 'Edificio', 'Pili', 'la reunión es el martes', T + 9 * 3600)],
    'mora': [(7, 'p9', 'Nico', 'Nico', 'el gasto común ya lo pagué', T)]}


def fetch(user):
    return lambda last, limit: [r for r in log[user] if r[0] > last][:limit]


for u in log:
    while M.add_whatsapp(db, u, fetch(u), 2) == 2:     # small steps, as a first run has
        pass


def texts(user='tomi'):
    return [r[0] for r in db.execute("SELECT text FROM passages WHERE username=? AND place='g1' "
                                     'ORDER BY first_ts', (user,))]


check('messages close in time are one passage, a long silence starts another', len(texts()) == 2, texts())
check('  with the chat, who said it, and no line for a picture',
      texts()[0] == '[Edificio]\nMora: Hola a todos\nMora: subió el gasto común, son 80 lucas\nYou: uf, ok', texts())
check('nothing new: nothing changes', M.add_whatsapp(db, 'tomi', fetch('tomi'), 2) == 0 and len(texts()) == 2)


def find(q, user='tomi', **kw):
    return M.search(db, user, kw.pop('source', 'wa'), q, **kw)


check('words, without their accents', [p['place'] for p in find('reunion')] == ['g1'], find('reunion'))
check('a whole question finds the word that matters', 'gasto común' in find('¿cuánto era el gasto del edificio?')[0]['text'])
check('punctuation cannot break it', find('"gasto" AND (NOT *') and find('"*(') == [])
check('other words for it need the model', find('expensas') == [])

while M.embed_some(db, 'm', embed):
    pass
check('every passage has a vector', M.waiting(db, 'm')[1] == 0, M.waiting(db, 'm'))
hit = find('expensas', model='m', embed=embed)
check('and with it they are found', len(hit) == 1 and 'gasto común' in hit[0]['text'], hit)
check("only the person's own", find('expensas', 'mora', model='m', embed=embed)[0]['place'] == 'p9'
      and find('gasto', 'nico', model='m', embed=embed) == [])
check('a hidden chat is left out', find('expensas', model='m', embed=embed, hidden=['g1']) == []
      and find('gasto', hidden=['g1']) == [])
check('one chat only', find('torta gasto', places=['p1'])[0]['place'] == 'p1' and find('gasto', places=[]) == [])
check('since', find('gasto', since=T + 3600) == [])


def down(_texts):
    raise OSError('no model')


check('the model is down: the words still answer', len(find('gasto', model='m', embed=down)) == 1)
check('vectors of another model are not compared', find('expensas', model='other', embed=embed) == [])

log['tomi'].append((8, 'g1', 'Edificio', 'Mora', 'llamen al plomero', T + 9 * 3600 + 60))
M.add_whatsapp(db, 'tomi', fetch('tomi'), 2)
check('a stretch still going grows', len(texts()) == 2 and texts()[1].endswith('llamen al plomero'), texts())
check('  its words are found at once', len(find('plomero')) == 1)
check('  and its meaning is read again', M.waiting(db, 'm')[1] == 1)


def grows(batch):
    db.execute("UPDATE passages SET text = text || ' x' WHERE model = ''")
    return embed(batch)


M.embed_some(db, 'm', grows)
check('text that changed while the model read keeps no vector of the old text', M.waiting(db, 'm')[1] == 1)

mails = [(1, 'Banco <a@example.com>', 'Aviso', 'línea\n' * 600, T), (2, 'Mora m@example.com', 'Torta', '', T)]
M.add_mail(db, 'tomi', lambda last, limit: [m for m in mails if m[0] > last][:limit])
check('a long email is several passages, each with its subject',
      len(find('aviso', source='mail', limit=50)) > 1, find('aviso', source='mail'))
check('an email with no text is still found by its subject', find('torta', source='mail')[0]['place'] == '2')
check('and mail never answers a WhatsApp search', all(p['place'] != '2' for p in find('torta')))

db.close()
check('the index survives being reopened', M.connect(path).execute('SELECT COUNT(*) FROM passages').fetchone()[0] > 4)

print('\nall checks passed' if not failures else f'\n{len(failures)} FAILED: {failures}')
sys.exit(1 if failures else 0)
