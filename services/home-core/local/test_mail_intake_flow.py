"""Forwarded mail, end to end: what is deleted, what waits, what is filed once.

Run: python test_mail_intake_flow.py   (needs Flask; skips loudly without it)

The reader deletes mail at the provider, so the cases worth pinning are the
ones where it must NOT: the backlog already in the mailbox the day it is
switched on, a message whose model turn did not happen, a document Paperless
did not take, and every message while nobody has listed an address. A fake
IMAP server, Paperless and model stand in; the app runs on a scratch copy with
invented people.
"""
import imaplib
import io
import json
import os
import shutil
import sys
import tempfile
from email.message import EmailMessage

from pypdf import PdfReader, PdfWriter

SRC = os.path.dirname(os.path.abspath(__file__))
try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-mailintake-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
_repo_i18n = os.path.join(SRC, "..", "..", "..", "i18n")
if not os.path.isdir(os.path.join(dst, "i18n")) and os.path.isdir(_repo_i18n):
    shutil.copytree(_repo_i18n, os.path.join(dst, "i18n"))
os.chdir(dst)
TOMI = '999000111'
with open('users.json', 'w') as f:
    json.dump([{'username': TOMI, 'member': 'user1', 'nanobot_id': 1, 'password': 'x'}], f)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32,
                  PAPERLESS_API_TOKEN_USER_1="tok-tomi")
sys.path.insert(0, dst)
import app as A  # noqa: E402

failures = []


def check(name, ok, why=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else "  -- " + why))
    if not ok:
        failures.append(name)


def mail(sender, to, subject='Aviso', body='Hola', pdf=False, headers=None, locked=None):
    m = EmailMessage()
    m['From'], m['To'], m['Subject'] = sender, to, subject
    for k, v in (headers or {}).items():
        m[k] = v
    m.set_content(body)
    if pdf:
        m.add_attachment(b'%PDF-1.4\n' + b'x' * 4000, maintype='application',
                         subtype='pdf', filename='factura.pdf')
    if locked:
        w = PdfWriter()
        w.add_blank_page(200, 200)
        w.encrypt(user_password=locked, algorithm='AES-256')
        out = io.BytesIO()
        w.write(out)
        m.add_attachment(out.getvalue(), maintype='application', subtype='pdf', filename='cartola.pdf')
    return bytes(m)


class FakeIMAP:
    """One INBOX, UIDs that only grow, and EXPUNGE that removes what is flagged."""
    box = {}
    flagged = set()
    tagged = set()       # carries the old fetcher's keyword
    old = set()          # arrived long before the reader first looked
    searches = []
    validity = 7
    capabilities = ('IMAP4REV1', 'UIDPLUS')

    def __init__(self, host, port, timeout=None):
        pass

    def login(self, user, secret):
        return 'OK', [b'']

    def select(self, name):
        return 'OK', [str(len(self.box)).encode()]

    def response(self, code):
        return code, [str(self.validity).encode()]

    def uid(self, cmd, *args):
        if cmd == 'search':
            FakeIMAP.searches.append(args)
            assert 'UNKEYWORD' in args and 'SINCE' in args, args
            hits = [u for u in sorted(self.box) if u not in FakeIMAP.tagged and u not in FakeIMAP.old]
            return 'OK', [' '.join(str(u) for u in hits).encode()]
        if cmd == 'fetch':
            u = int(args[0])
            return 'OK', [(f'{u} (BODY[] {{1}}'.encode(), self.box[u]), b')']
        if cmd == 'store':
            FakeIMAP.flagged.add(int(args[0]))
            return 'OK', [b'']
        if cmd == 'expunge':
            for u in [int(x) for x in args[0].split(',')]:
                if u in FakeIMAP.flagged:
                    self.box.pop(u, None)
                    FakeIMAP.flagged.discard(u)
            return 'OK', [b'']
        raise AssertionError(cmd)

    def logout(self):
        pass


imaplib.IMAP4_SSL = FakeIMAP
A._project_decrypt = lambda blob: 'pw'
A.PAPERLESS_URL = 'http://paperless.test'
filed, asked, told = [], [], []
paperless_up = {'ok': True}
model = {'reply': 'CREATED: pagar la luz el jueves 9 a las 10\nREMIND: 2099-01-01 09:00 | Pagar la luz'}


def fake_file(username, att, title):
    if paperless_up['ok']:
        filed.append((username, att.filename))
    return paperless_up['ok']


def fake_notify(username, prompt, **kw):
    asked.append((username, kw.get('profile'), prompt))
    return model['reply']


A._paperless_file = fake_file
A._alfred_notify = fake_notify
A.append_user_history = lambda username, entry: told.append((username, entry['text']))
A.send_ntfy = lambda *a, **k: True
A._user_watching = lambda u: True

A.init_profiles_db()
A.init_wa_db()
A.init_mail_archive_db()
conn = A._profiles_conn()
conn.execute("INSERT INTO email_accounts (instance, address, imap_host, imap_username, imap_secret, purpose) "
             "VALUES ('user1', 'documentos@example.com', 'imap.example.com', 'documentos@example.com', 'blob', 'intake')")
conn.commit()

# The channel must never be handed the intake mailbox.
conn.execute("INSERT OR IGNORE INTO nanobot_profiles (instance, username, display_name, enabled) "
             "VALUES ('user1', ?, 'Tomi', 1)", (TOMI,))
# A rule on it, because a mailbox with no rules is never handed over anyway
# and the check below would pass for that reason alone.
conn.execute("INSERT INTO email_rules (account_id, match_kind, pattern, can_read) VALUES (1, 'from', '*', 1)")
conn.commit()
conn.execute("UPDATE email_accounts SET purpose='channel' WHERE id=1")
conn.commit()
check('(control: as a channel mailbox it would be handed over)',
      'documentos@example.com' in json.dumps(A._profiles_export('user1')))
conn.execute("UPDATE email_accounts SET purpose='intake' WHERE id=1")
conn.commit()
conn.close()
check('the email channel is not given the intake mailbox',
      'documentos@example.com' not in json.dumps(A._profiles_export('user1')),
      json.dumps(A._profiles_export('user1'))[:300])

# Nobody listed yet: nothing is read and nothing is deleted.
FakeIMAP.box = {1: mail('a@x.example', 'tomi@example.org'), 2: mail('b@x.example', 'otro@example.com')}
A._mail_intake_pass()
check('with no addresses listed, the mailbox is left alone', sorted(FakeIMAP.box) == [1, 2])

conn = A._profiles_conn()
conn.execute("INSERT INTO mail_intake_addresses (address, username) VALUES ('tomi@example.org', ?)", (TOMI,))
conn.commit()
conn.close()

# First pass with a list. What the old fetcher filed (its keyword) and what is
# older than the look-back stay; a mail that arrived before the mailbox was
# entered here -- forwarding is switched on first -- is read.
FakeIMAP.tagged.add(1)
FakeIMAP.old.add(2)
model['reply'] = A.WA_SCOUT_SILENT
FakeIMAP.box[3] = mail('colegio@example.com', 'tomi@example.org', 'Reunión', 'Nada urgente.')
A._mail_intake_pass()
check("what Paperless filed and what is old are left as they are", sorted(FakeIMAP.box) == [1, 2],
      str(sorted(FakeIMAP.box)))
check('a mail that was waiting before the first look is read', len(asked) == 1, str(len(asked)))
check('the search excludes the old fetcher\'s keyword',
      FakeIMAP.searches and FakeIMAP.searches[-1][2] == A.MAIL_INTAKE_FILED_KEYWORD, str(FakeIMAP.searches[-1:]))
asked.clear()
model['reply'] = 'CREATED: pagar la luz el jueves 9 a las 10\nREMIND: 2099-01-01 09:00 | Pagar la luz'

# New mail: Tomi's forwarded bill, a stranger, and Gmail's confirmation.
link = 'https://mail-settings.google.com/mail/vf-abc'
FakeIMAP.box.update({
    3: mail('Luz <avisos@luz.example>', 'tomi@example.org', 'Boleta', 'Vence el jueves 9.', pdf=True,
            headers={'X-Forwarded-For': 'tomi@example.org documentos@example.com'}),
    4: mail('promo@tienda.example', 'documentos@example.com', 'Oferta', 'Compre ya', pdf=True),
    5: mail('forwarding-noreply@google.com', 'documentos@example.com', 'Gmail Forwarding Confirmation',
            f'tomi@example.org has requested to automatically forward mail.\n{link}\n'),
})
A._mail_intake_pass()
check('handled mail is deleted, the backlog kept', sorted(FakeIMAP.box) == [1, 2], str(sorted(FakeIMAP.box)))
check("Tomi's document is filed with his account, the stranger's is not",
      filed == [(TOMI, 'factura.pdf')], str(filed))
check('only the local-model profile reads it', [(u, p) for u, p, _ in asked] == [(TOMI, 'private')],
      str([(u, p) for u, p, _ in asked]))
check("the stranger's text never reaches a model", not any('Compre ya' in p for _, _, p in asked))
check('the reminder is told in the chat, with the document',
      any('pagar la luz' in t and 'Paperless' in t for _, t in told), str(told))
check("Gmail's confirmation link reaches Tomi", any(link in t for u, t in told if u == TOMI), str(told))

# The model is down: the mail waits, and its document is not filed twice.
filed.clear(); asked.clear(); told.clear()
model['reply'] = None
FakeIMAP.box[6] = mail('banco@example.com', 'tomi@example.org', 'Cartola', 'Su cartola.', pdf=True)
A._mail_intake_pass()
check('with the model down, the mail waits', 6 in FakeIMAP.box)
check('...and nothing is filed before it has answered', filed == [], str(filed))
model['reply'] = A.WA_SCOUT_SILENT
A._mail_intake_pass()
check('when the model answers, it is deleted', 6 not in FakeIMAP.box)
check('...and its document is filed once', filed == [(TOMI, 'factura.pdf')], str(filed))
check('a silent verdict still says a document was filed, without a push',
      any('Guardé factura.pdf' in t for _, t in told), str(told))

# Paperless refuses: the mail waits for it.
filed.clear()
paperless_up['ok'] = False
FakeIMAP.box[7] = mail('banco@example.com', 'tomi@example.org', 'Otra', 'x', pdf=True)
A._mail_intake_pass()
check('with Paperless down, the mail waits', 7 in FakeIMAP.box)
paperless_up['ok'] = True
A._mail_intake_pass()
check('once Paperless takes it, it is deleted', 7 not in FakeIMAP.box and filed == [(TOMI, 'factura.pdf')],
      str((sorted(FakeIMAP.box), filed)))

# Spam, by a filter's flag: not read, not filed, said quietly.
filed.clear(); asked.clear(); told.clear()
model['reply'] = 'CREATED: no debería'
FakeIMAP.box[8] = mail('promo@x.example', 'tomi@example.org', 'Gane', 'Gane ya', pdf=True,
                       headers={'X-Spam-Flag': 'YES'})
A._mail_intake_pass()
check('spam is deleted without a model or a filing', 8 not in FakeIMAP.box and not asked and not filed)
check('...and is said quietly in the chat', any('por spam' in t for _, t in told), str(told))

# Phishing: the model says so, nothing is filed, the person is warned.
told.clear()
model['reply'] = 'PHISHING: pretends to be the bank; the link goes to an unrelated domain'
FakeIMAP.box[9] = mail('Banco <avisos@banco.example>', 'tomi@example.org', 'Verifique su cuenta',
                       'Ingrese aquí', pdf=True)
A._mail_intake_pass()
check('phishing: its attachment is never filed', 9 not in FakeIMAP.box and not filed, str(filed))
check('...and the warning reaches the chat', any('estafa' in t and 'Verifique' in t for _, t in told), str(told))
check('the model was shown the sender checks and the link domains',
      'Sender checks' in asked[-1][2] and 'Links in it go to' in asked[-1][2])

# Paperless down after the model answered: the retry does not ask again.
asked.clear(); filed.clear()
model['reply'] = 'CREATED: pagar el jueves'
paperless_up['ok'] = False
FakeIMAP.box[10] = mail('banco@example.com', 'tomi@example.org', 'Cuota', 'Vence el jueves.', pdf=True)
A._mail_intake_pass()
paperless_up['ok'] = True
A._mail_intake_pass()
check('a retry for Paperless does not ask the model twice', len(asked) == 1 and 10 not in FakeIMAP.box,
      str((len(asked), sorted(FakeIMAP.box))))

# What was handled is kept, in the house, for its owner only.
A.init_mail_archive_db()
import sqlite3 as _sq  # noqa: E402
kept = _sq.connect(A.MAIL_DB_PATH).execute(
    'SELECT username, subject, body FROM mail_archive').fetchall()
subjects = {r[1] for r in kept}
check('every handled email is kept', {'Reunión', 'Boleta', 'Cuota'} <= subjects, str(subjects))
check('...with its whole text', any('Vence el jueves' in r[2] for r in kept))
check('...as its owner\'s', all(r[0] == TOMI for r in kept))
check('spam is not kept', 'Gane' not in subjects, str(subjects))
check('the phishing email is kept, with the warning', 'Verifique su cuenta' in subjects)

# Keeping fails: the provider's copy stays for next time.
real_keep = A._mail_archive_keep
A._mail_archive_keep = lambda *a, **k: (_ for _ in ()).throw(OSError('disk full'))
FakeIMAP.box[11] = mail('colegio@example.com', 'tomi@example.org', 'Paseo', 'El viernes.')
try:
    A._mail_intake_pass()
except Exception:
    pass
A._mail_archive_keep = real_keep
check('an email that could not be kept is not deleted', 11 in FakeIMAP.box, str(sorted(FakeIMAP.box)))
A._mail_intake_pass()
check('...and is kept and deleted on the next pass', 11 not in FakeIMAP.box)

# The same letter twice (forwarded on by a second address): asked once.
asked.clear()
dup = mail('colegio@example.com', 'tomi@example.org', 'Acto', 'El acto es el viernes.',
           headers={'Message-ID': '<acto-1@example.com>'})
FakeIMAP.box[12] = dup
A._mail_intake_pass()
FakeIMAP.box[13] = dup
A._mail_intake_pass()
check('the same email by a second road is not read twice', len(asked) == 1 and 13 not in FakeIMAP.box,
      str((len(asked), sorted(FakeIMAP.box))))

# A statement locked with a piece of the owner's ID number is filed unlocked;
# one locked with anything else is filed as it came, and said.
asked.clear(); told.clear(); filed.clear()
model['reply'] = A.WA_SCOUT_SILENT
filed_data = []
A._paperless_file = lambda u, att, title: filed_data.append(att.data) or True
FakeIMAP.box[14] = mail('banco@example.com', 'tomi@example.org', 'Cartola', 'Adjunta su cartola.', locked='0011')
A._mail_intake_pass()
check('a PDF locked with the id is filed unlocked',
      len(filed_data) == 1 and not PdfReader(io.BytesIO(filed_data[0])).is_encrypted and 14 not in FakeIMAP.box)
check('...without a word about it', not any('locked' in t for _, t in told), str(told))
filed_data.clear()
FakeIMAP.box[15] = mail('banco@example.com', 'tomi@example.org', 'Cartola', 'Adjunta otra.', locked='nada-que-ver')
A._mail_intake_pass()
check('one nothing opens is filed locked', len(filed_data) == 1 and PdfReader(io.BytesIO(filed_data[0])).is_encrypted)
check('...and the person is told', any('cartola.pdf tiene una contraseña' in t for _, t in told), str(told))
A._paperless_file = fake_file

# A plugin that takes statements: the model names it, the portal sends the
# (unlocked) file there as its owner, and says so in one line.
A.PLUGIN_DOCUMENTS = [{'name': 'finance', 'url': 'http://finance.test/api/statements/ingest',
                       'takes': 'bank and credit card statements'}]
sent, told[:] = [], []
taken = {'ok': True}
A._document_send = lambda u, dest, att: (sent.append((u, dest, att.filename, att.data)) or
                                         (taken['ok'], '12 movements' if taken['ok'] else 'not a statement'))
asked.clear()
model['reply'] = A.WA_SCOUT_SILENT + '\nSEND: cartola.pdf -> finance\nSEND: inventado.pdf -> finance\nSEND: cartola.pdf -> nadie'
FakeIMAP.box[16] = mail('banco@example.com', 'tomi@example.org', 'Cartola', 'Su cartola.', locked='0011')
A._mail_intake_pass()
check('the model is told where documents may go', asked and 'finance takes bank and credit card statements' in asked[-1][2], str(len(asked)) + (asked[-1][2][-600:] if asked else ''))
check('the statement is sent to the destination named, as its owner, unlocked',
      [(u, d, n) for u, d, n, _ in sent] == [(TOMI, 'finance', 'cartola.pdf')]
      and not PdfReader(io.BytesIO(sent[0][3])).is_encrypted, str([(u, d, n) for u, d, n, _ in sent]))
check('...and it is said, with what the service answered',
      any('cartola.pdf → finance: 12 movements' in t for _, t in told), str(told))
check('a silent verdict stays silent: the SEND lines are not the answer',
      not any('SEND' in t for _, t in told), str(told))
sent.clear(); told.clear(); asked.clear()
taken['ok'] = False
model['reply'] = 'SEND: 1 -> finance'
FakeIMAP.box[17] = mail('banco@example.com', 'tomi@example.org', 'Otra', 'Otra cartola.', locked='0011')
A._mail_intake_pass()
check('an attachment named by its number is sent too', [d for _, d, _, _ in sent] == ['finance'], str(sent))
check('one it did not take is said, and is still in Paperless',
      any('finance no aceptó cartola.pdf (not a statement) — está en Paperless' in t for _, t in told), str(told))
check('...and the mail is deleted all the same', 17 not in FakeIMAP.box)
sent.clear(); asked.clear()
model['reply'] = 'PHISHING: pretends to be the bank\nSEND: cartola.pdf -> finance'
FakeIMAP.box[18] = mail('banco@example.com', 'tomi@example.org', 'Urgente', 'Verifique.', locked='0011')
A._mail_intake_pass()
check('phishing is never sent anywhere', sent == [], str(sent))
check('a line written with a real arrow is read the same',
      A._mail_intake_sends('SILENCE\nSEND: cartola.pdf → finance', ['cartola.pdf'])
      == ('SILENCE', [('cartola.pdf', 'finance')]))
A.PLUGIN_DOCUMENTS = []
asked.clear()
model['reply'] = A.WA_SCOUT_SILENT
FakeIMAP.box[19] = mail('banco@example.com', 'tomi@example.org', 'Sin destinos', 'Cartola.', pdf=True)
A._mail_intake_pass()
check('with no destination declared, the model is not asked about one', 'SEND:' not in asked[-1][2])

# The API: a person reads their own, never somebody else's.
c = A.app.test_client()
def as_user(u):
    with c.session_transaction() as s_:
        s_['user'] = u
as_user(TOMI)
r = c.get('/mail/api/search?q=jueves').get_json()
check('search finds by words in the text', r and r['results'] and r['results'][0]['subject'] in ('Cuota', 'Boleta'), str(r))
mid = r['results'][0]['id']
full = c.get(f'/mail/api/message/{mid}').get_json()
check('read returns the whole text', 'Vence el jueves' in full.get('body', ''), str(full))
as_user('999000222')
check('somebody else finds nothing', c.get('/mail/api/search?q=jueves').get_json()['results'] == [])
check('...and cannot read it by id', c.get(f'/mail/api/message/{mid}').status_code == 404)

shutil.rmtree(tmp, ignore_errors=True)
print("\nall checks passed" if not failures else f"\n{len(failures)} failed")
sys.exit(1 if failures else 0)
