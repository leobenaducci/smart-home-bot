"""Finding a topic in the kept WhatsApp messages and email.

The stores (whatsapp.db, mail.db) hold single messages, and matching their
letters only finds a topic by the exact word somebody typed: "expensas" never
met "gasto común", and one line -- "ok, a las 5" -- means nothing by itself.
So this keeps a second, derived index of *passages*:

- a WhatsApp passage is a stretch of one chat (messages close in time), an
  email passage is a part of one email with its subject and sender on top;
- each is in a full-text index (accents folded, ranked, several words) and,
  when the household has an embedding model, has a vector for what it means;
- a search ranks by both and merges the two orders (reciprocal rank fusion).

The index is one SQLite file that can be deleted at any time: it is rebuilt
from the stores. Everything in it is private messages, so it is only ever read
for the person it belongs to, and the embedding model has to be a local one
(deploy.py refuses anything else).

Nothing here knows about Flask; app.py owns the routes, the thread and who is
allowed to ask.
"""
import array
import math
import re
import sqlite3
import time

VERSION = 2                 # a change to how passages are cut rebuilds the index
WA_GAP_S = 2 * 3600         # silence that ends a stretch of conversation
WA_PASSAGE_CHARS = 900
WA_PASSAGE_MESSAGES = 20
MAIL_PART_CHARS = 1200
MAIL_PARTS_MAX = 12
CANDIDATES = 60             # how many each ranking contributes
RRF_K = 60
MIN_SIMILARITY = 0.30       # below it a "nearest" passage is only the least far
BATCH = 16

# Messages with no words in them. Counted as seen, never indexed.
_NO_TEXT = re.compile(r'^\s*\[(?:image|file|video|sticker|audio|voice message)\b[^\]]*\]\s*$', re.I)

# Question words and glue, in both languages people here type. They are in
# every passage, and OR-ing them in buries the word that mattered.
_STOP = frozenset('''
a al algo and any are as at be by con cual cuando cuanto de del did do does
donde el en era es esa ese eso esta este esto fue for from ha hay how i in is
it la las le les lo los me mi mis my no nos o of on or para pero por porque que
quien se si sin sobre su sus te the their this to tu un una was we were what
when where which who will with y ya yo you your
'''.split())


def connect(path):
    conn = sqlite3.connect(path, isolation_level=None, timeout=15)
    conn.execute('PRAGMA journal_mode=WAL')
    if conn.execute('PRAGMA user_version').fetchone()[0] != VERSION:
        conn.executescript(f'''
            BEGIN IMMEDIATE;
            DROP TABLE IF EXISTS passages;
            DROP TABLE IF EXISTS passages_fts;
            DROP TABLE IF EXISTS seen;
            CREATE TABLE passages (
                id INTEGER PRIMARY KEY,
                username TEXT NOT NULL,          -- login id: whose messages
                source TEXT NOT NULL,            -- 'wa' | 'mail'
                place TEXT NOT NULL,             -- the chat, or the email's id
                first_ts INTEGER NOT NULL,
                last_ts INTEGER NOT NULL,
                messages INTEGER NOT NULL DEFAULT 1,
                text TEXT NOT NULL,
                model TEXT NOT NULL DEFAULT '',  -- what made vec; '' = not yet
                vec BLOB
            );
            CREATE INDEX passages_place ON passages(username, source, place, last_ts);
            CREATE INDEX passages_model ON passages(model);
            CREATE VIRTUAL TABLE passages_fts USING fts5(
                text, tokenize = "unicode61 remove_diacritics 2");
            CREATE TABLE seen (username TEXT, source TEXT, last_id INTEGER NOT NULL,
                               PRIMARY KEY (username, source));
            PRAGMA user_version = {VERSION};
            COMMIT;''')
    return conn


def _add(conn, username, source, place, first_ts, last_ts, messages, text):
    pid = conn.execute(
        'INSERT INTO passages (username, source, place, first_ts, last_ts, messages, text) '
        'VALUES (?,?,?,?,?,?,?)', (username, source, place, first_ts, last_ts, messages, text)).lastrowid
    conn.execute('INSERT INTO passages_fts (rowid, text) VALUES (?,?)', (pid, text))


def _last_seen(conn, username, source):
    row = conn.execute('SELECT last_id FROM seen WHERE username = ? AND source = ?',
                       (username, source)).fetchone()
    return row[0] if row else 0


def _mark_seen(conn, username, source, last_id):
    conn.execute('INSERT INTO seen VALUES (?,?,?) ON CONFLICT (username, source) '
                 'DO UPDATE SET last_id = excluded.last_id', (username, source, last_id))


def add_whatsapp(conn, username, fetch, limit=2000):
    """Index messages newer than the last one seen. *fetch(last_id, limit)*
    gives (id, chat_id, chat name, who, text, ts) by id, and for a phone call a
    seventh: which one, whose words are never joined to another's. Returns how
    many it read; call again while that equals *limit*."""
    conn.execute('BEGIN IMMEDIATE')
    try:
        rows = fetch(_last_seen(conn, username, 'wa'), limit)
        chats = {}
        for r in rows:
            if (r[4] or '').strip() and not _NO_TEXT.match(r[4]):
                chats.setdefault(r[1], []).append(r)
        for chat_id, msgs in chats.items():
            msgs.sort(key=lambda r: (r[5], r[0]))
            # The chat's newest stretch may still be going: it grows, and its
            # vector is made again.
            tail = conn.execute(
                "SELECT id, first_ts, last_ts, messages, text FROM passages WHERE username = ? "
                "AND source = 'wa' AND place = ? ORDER BY last_ts DESC, id DESC LIMIT 1",
                (username, chat_id)).fetchone()
            cur = list(tail[1:]) if tail else None
            grown = tail[0] if tail else None
            changed = False

            def flush():
                if grown is None:
                    _add(conn, username, 'wa', chat_id, *cur)
                elif changed:
                    conn.execute("UPDATE passages SET first_ts=?, last_ts=?, messages=?, text=?, "
                                 "model='', vec=NULL WHERE id=?", (*cur, grown))
                    conn.execute('DELETE FROM passages_fts WHERE rowid=?', (grown,))
                    conn.execute('INSERT INTO passages_fts (rowid, text) VALUES (?,?)', (grown, cur[3]))

            alone = None
            for _id, _chat, name, who, text, ts, *whole in msgs:
                line = (f'{who}: ' if who else '') + re.sub(r'\s+', ' ', text).strip()
                # One phone call is not the same conversation as the next.
                new, alone = bool(whole) and whole[0] != alone, whole[0] if whole else None
                if cur and not new and 0 <= ts - cur[1] <= WA_GAP_S and cur[2] < WA_PASSAGE_MESSAGES \
                        and len(cur[3]) + len(line) <= WA_PASSAGE_CHARS:
                    cur[1], cur[2], cur[3] = ts, cur[2] + 1, cur[3] + '\n' + line
                    changed = True
                    continue
                if cur:
                    flush()
                cur, grown, changed = [ts, ts, 1, (f'[{name}]\n' if name else '') + line], None, True
            if cur:
                flush()
        if rows:
            _mark_seen(conn, username, 'wa', max(r[0] for r in rows))
        conn.execute('COMMIT')
        return len(rows)
    except BaseException:
        conn.execute('ROLLBACK')
        raise


def mail_parts(text):
    """An email's text in parts of about MAIL_PART_CHARS, cut between lines."""
    parts, cur = [], ''
    for line in re.sub(r'[ \t]+', ' ', text or '').split('\n'):
        line = line.strip()
        if not line:
            continue
        while len(line) > MAIL_PART_CHARS:
            parts.append(line[:MAIL_PART_CHARS])
            line = line[MAIL_PART_CHARS:]
        if cur and len(cur) + len(line) > MAIL_PART_CHARS:
            parts.append(cur)
            cur = ''
        cur += ('\n' if cur else '') + line
    if cur:
        parts.append(cur)
    return parts[:MAIL_PARTS_MAX] or ['']


def add_mail(conn, username, fetch, limit=200):
    """The same for email. *fetch* gives (id, sender, subject, body, ts)."""
    conn.execute('BEGIN IMMEDIATE')
    try:
        rows = fetch(_last_seen(conn, username, 'mail'), limit)
        for mail_id, sender, subject, body, ts in rows:
            for part in mail_parts(body):
                _add(conn, username, 'mail', str(mail_id), ts, ts, 1,
                     f'{subject}\n{sender}\n{part}'.strip())
        if rows:
            _mark_seen(conn, username, 'mail', max(r[0] for r in rows))
        conn.execute('COMMIT')
        return len(rows)
    except BaseException:
        conn.execute('ROLLBACK')
        raise


def _pack(vector):
    """Unit length, as 32-bit floats: a dot product is then the similarity."""
    norm = math.sqrt(math.sumprod(vector, vector)) or 1.0
    return array.array('f', [x / norm for x in vector]).tobytes()


def embed_some(conn, model, embed, batch=BATCH):
    """Give the next passages their vectors. *embed(texts)* returns one vector
    per text. Returns how many were done; 0 when there are none left."""
    rows = conn.execute('SELECT id, text FROM passages WHERE model != ? ORDER BY last_ts DESC LIMIT ?',
                        (model, batch)).fetchall()
    if not rows:
        return 0
    vectors = embed([f'title: none | text: {text}' for _, text in rows])
    if len(vectors) != len(rows):
        raise ValueError(f'{len(vectors)} vectors for {len(rows)} texts')
    # A stretch that grew while the model worked has other words now, and is
    # still marked as having none: only the text that was read gets the vector.
    conn.executemany('UPDATE passages SET vec = ?, model = ? WHERE id = ? AND text = ?',
                     [(_pack(v), model, pid, text) for (pid, text), v in zip(rows, vectors)])
    return len(rows)


def fts_query(q):
    """What somebody typed, as an FTS5 query that cannot be a syntax error."""
    words = re.findall(r'\w+', (q or '').lower())
    words = [w for w in words if w not in _STOP] or words
    return ' OR '.join(f'"{w}"*' if len(w) >= 4 else f'"{w}"' for w in dict.fromkeys(words[:16]))


def search(conn, username, source, q, *, model='', embed=None, since=0, places=None,
           hidden=(), limit=8):
    """The passages about *q*, best first. *places* keeps only those chats (or
    emails); *hidden* leaves chats out. Without a model, or when it does not
    answer, the words alone decide."""
    where, args = ['p.username = ?', 'p.source = ?', 'p.last_ts >= ?'], [username, source, since]
    if places is not None:
        if not places:
            return []
        where.append(f"p.place IN ({','.join('?' * len(places))})")
        args += list(places)
    if hidden:
        where.append(f"p.place NOT IN ({','.join('?' * len(hidden))})")
        args += list(hidden)
    where = ' AND '.join(where)
    ranks = []
    match = fts_query(q)
    if match:
        ranks.append([r[0] for r in conn.execute(
            f'SELECT p.id FROM passages_fts f JOIN passages p ON p.id = f.rowid '
            f'WHERE passages_fts MATCH ? AND {where} ORDER BY bm25(passages_fts) LIMIT ?',
            (match, *args, CANDIDATES))])
    if model and embed:
        try:
            wanted = array.array('f', _pack(embed([f'task: search result | query: {q}'])[0]))
        except Exception:  # noqa: BLE001 - the words still answer
            wanted = None
        if wanted is not None:
            near = []
            for pid, vec in conn.execute(
                    f'SELECT p.id, p.vec FROM passages p WHERE {where} AND p.model = ?', (*args, model)):
                v = array.array('f', vec)
                if len(v) == len(wanted):
                    s = math.sumprod(wanted, v)
                    if s >= MIN_SIMILARITY:
                        near.append((s, pid))
            near.sort(reverse=True)
            ranks.append([pid for _, pid in near[:CANDIDATES]])
    score = {}
    for ids in ranks:
        for n, pid in enumerate(ids):
            score[pid] = score.get(pid, 0) + 1 / (RRF_K + n + 1)
    best = sorted(score, key=lambda pid: -score[pid])[:limit]
    if not best:
        return []
    rows = {r[0]: r for r in conn.execute(
        f"SELECT id, place, first_ts, last_ts, messages, text FROM passages "
        f"WHERE id IN ({','.join('?' * len(best))})", best)}
    return [dict(zip(('place', 'first_ts', 'last_ts', 'messages', 'text'), rows[pid][1:])) for pid in best]


def waiting(conn, model):
    """(passages, how many still have no vector from *model*)."""
    return conn.execute('SELECT COUNT(*), COALESCE(SUM(model != ?), 0) FROM passages', (model,)).fetchone()
