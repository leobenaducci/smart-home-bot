"""Deleted projects, for the thirty days in which deleting can be undone.

A project here is a conversation of a profession that has projects (app.py,
LASTING_SPACES). Deleting one takes its messages out of the history and keeps
them here, so everything that reads the history -- the list, the search, the
nightly review -- has nothing to skip. What it had elsewhere (its folder, its
repository, the assistant's session) stays where it is until the thirty days
are over, and app.py deletes that.

An answer that was still on its way when the project was deleted is kept with
it, not filed as a new conversation of one message.
"""
import json
import os
import sqlite3
import time

KEEP_S = 30 * 24 * 3600


class ProjectBin:
    def __init__(self, path):
        self.path = path

    def _run(self, sql, args=()):
        conn = sqlite3.connect(self.path, timeout=20)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                return [dict(r) for r in conn.execute(sql, args)]
        finally:
            conn.close()

    def init_db(self):
        self._run('''CREATE TABLE IF NOT EXISTS project_bin (
            username TEXT NOT NULL,          -- login id
            space TEXT NOT NULL,
            conv INTEGER NOT NULL,
            name TEXT NOT NULL,
            days TEXT NOT NULL,              -- {day: [messages]}, as they were filed
            deleted INTEGER NOT NULL,
            PRIMARY KEY (username, space, conv))''')

    def put(self, username, space, conv, name, days):
        """Keep them. One that is here already -- deleting it stopped half way --
        gains what it lacks and loses nothing."""
        conn = sqlite3.connect(self.path, timeout=20)
        try:
            conn.isolation_level = None
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT days FROM project_bin WHERE username=? AND space=? AND conv=?',
                               (username, space, conv)).fetchone()
            kept = json.loads(row[0]) if row else {}
            for day, msgs in days.items():
                had = kept.setdefault(day, [])
                had += [m for m in msgs if m not in had]
            conn.execute('INSERT OR REPLACE INTO project_bin VALUES (?,?,?,?,?,?)',
                         (username, space, conv, name, json.dumps(kept), int(time.time())))
            conn.execute('COMMIT')
        finally:
            conn.close()

    def get(self, username, space, conv):
        rows = self._run('SELECT * FROM project_bin WHERE username=? AND space=? AND conv=?', (username, space, conv))
        return {**rows[0], 'days': json.loads(rows[0]['days'])} if rows else None

    def held(self, username, space, conv):
        """Is this one deleted? Asked before every message is filed, so a store
        that cannot be read answers no: the message is what must not be lost."""
        if not conv or not os.path.exists(self.path):
            return False
        try:
            return bool(self._run('SELECT 1 FROM project_bin WHERE username=? AND space=? AND conv=?',
                                  (username, space, int(conv))))
        except (sqlite3.Error, TypeError, ValueError):
            return False

    def add(self, username, space, conv, day, msg):
        """A message that came after. False when the project is back by now."""
        conn = sqlite3.connect(self.path, timeout=20)
        try:
            conn.isolation_level = None
            conn.execute('BEGIN IMMEDIATE')
            who = (username, space, int(conv))
            row = conn.execute('SELECT days FROM project_bin WHERE username=? AND space=? AND conv=?', who).fetchone()
            if row:
                days = json.loads(row[0])
                days.setdefault(day, []).append(msg)
                conn.execute('UPDATE project_bin SET days=? WHERE username=? AND space=? AND conv=?',
                             (json.dumps(days), *who))
            conn.execute('COMMIT')
            return bool(row)
        finally:
            conn.close()

    def list(self, username, space):
        return self._run('SELECT conv, name, deleted FROM project_bin WHERE username=? AND space=? '
                         'ORDER BY deleted DESC', (username, space))

    def over(self, now=None):
        """The ones whose thirty days are up."""
        return [self.get(r['username'], r['space'], r['conv']) for r in self._run(
            'SELECT username, space, conv FROM project_bin WHERE deleted < ?', ((now or time.time()) - KEEP_S,))]

    def drop(self, username, space, conv):
        self._run('DELETE FROM project_bin WHERE username=? AND space=? AND conv=?', (username, space, conv))
