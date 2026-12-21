"""A profile follows its person when the assistant ids are renumbered.

Run: python test_profiles_rekey.py   (needs Flask; skips loudly without it)

Profiles are keyed on `user<nanobot_id>` and an assistant fetches its config by
that key. They were seeded once and never moved, so after a renumbering one
member's assistant was handed another member's row -- mailbox included. This
pins the repair: rows (and their mailboxes) move to the id their login has now,
a rotation works, and a second run changes nothing.
"""
import json
import os
import shutil
import sys
import tempfile

SRC = os.path.dirname(os.path.abspath(__file__))
try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-rekey-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
os.chdir(dst)
TOMI, MORA, JUANA = '999000111', '999000222', '999000333'
with open('users.json', 'w') as f:
    json.dump([{'username': TOMI, 'member': 'user1', 'nanobot_id': 1, 'password': 'x'},
               {'username': MORA, 'member': 'user2', 'nanobot_id': 2, 'password': 'x'},
               {'username': JUANA, 'member': 'user3', 'nanobot_id': 3, 'password': 'x'}], f)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32, DEBUG_API_KEY="d" * 32)
sys.path.insert(0, dst)
import app as A  # noqa: E402

failures = []


def check(name, ok, why=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else "  -- " + why))
    if not ok:
        failures.append(name)


def state():
    conn = A._profiles_conn()
    try:
        return ({r['instance']: r['username'] for r in conn.execute('SELECT * FROM nanobot_profiles')},
                {r['address']: r['instance'] for r in conn.execute('SELECT * FROM email_accounts')})
    finally:
        conn.close()


# The shape it was found in: seeded under the old numbering (Juana 1, Tomi 2,
# Mora 3), with Tomi's mailbox on his old row.
A.init_profiles_db()
conn = A._profiles_conn()
conn.execute('DELETE FROM nanobot_profiles')
for inst, login in (('user1', JUANA), ('user2', TOMI), ('user3', MORA)):
    conn.execute("INSERT INTO nanobot_profiles (instance, username, display_name, enabled) VALUES (?,?,'',1)",
                 (inst, login))
conn.execute("INSERT INTO email_accounts (instance, address, is_alfred) VALUES ('user2', 'alfred@example.com', 1)")
conn.commit()
conn.close()

A.init_profiles_db()
profiles, boxes = state()
check('every row is under its person\'s id now',
      profiles == {'user1': TOMI, 'user2': MORA, 'user3': JUANA}, str(profiles))
check("Tomi's mailbox moved with him", boxes == {'alfred@example.com': 'user1'}, str(boxes))

A.init_profiles_db()
check('a second start changes nothing', state() == (profiles, boxes))

# A login with no assistant any more keeps its row where it is, and a row in
# the way of a move is not overwritten.
with open('users.json', 'w') as f:
    json.dump([{'username': TOMI, 'member': 'user1', 'nanobot_id': 1, 'password': 'x'},
               {'username': MORA, 'member': 'user2', 'nanobot_id': 3, 'password': 'x'}], f)
A.init_profiles_db()
profiles, _ = state()
check('a move onto a row that stays is refused, not merged',
      profiles.get('user3') == JUANA and profiles.get('user2') == MORA, str(profiles))

shutil.rmtree(tmp, ignore_errors=True)
print("\nall checks passed" if not failures else f"\n{len(failures)} failed")
sys.exit(1 if failures else 0)
