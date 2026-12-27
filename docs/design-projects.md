# Projects of the Architect and the Designer

Every conversation with one of them is a project. There is nothing to choose and
nothing to set up: the first message makes it.

- **It lasts.** Silence does not end it, and neither does midnight: picked up a
  week later it is the same conversation, filed under the day it started, and
  the same assistant session. An empty chat offers the last projects, so going on
  with a drawing does not start another by accident.
- **It has a folder**, `alfred/projects/<name>/` in the person's own files, named
  after what they first asked for. What the profession makes goes there; a file an
  answer links to from somewhere else (a document, a CAD program with a folder of
  its own) is saved with it.
- **It has a past.** After every answer, and whenever somebody opens the canvas,
  what changed in the folder is saved on the house's git server as one version,
  called what the person asked for. What was changed in the folder by hand is a
  version too.

The canvas lists the project's files and, for the one on show, its versions.
Picking an older one shows it in the same place; "Use this version" makes it the
file again, as one more version, so nothing is lost by going back.

## The git server

`services.git-server.enabled: true`, on the admin page; deploy `git-server` and
`home-core`. Without it a project is its folder: same files, no versions.

It is [Forgejo](https://forgejo.org) (open source, GPL), unmodified, on the
long-support line (`deploy/units/git-server/Dockerfile` pins it by content).

- It listens on `127.0.0.1` only. The portal is its one client, with one account
  (`house`) whose password the deployer derives; nobody signs in to it, and the
  portal answers for whose project is whose.
- Each person is an organization (`person-<login>`) and each project a private
  repository in it. The files keep their names, so a repository cloned by hand is
  the project.
- Actions, packages, mirrors, federation and its own update check are off: it
  runs nobody's code and calls nobody.
- **Backed up** with everything else: `{state}/git-server` (`backups.md`). They are
  ordinary bare repositories under `git/repositories/`, readable with plain `git`
  if the server is ever gone. `designs.db`, in the portal's state, says which
  conversation each project is.

To look inside one, on the machine itself (`safe.directory` only if another
user owns the files):

```bash
git clone <state>/git-server/git/repositories/person-<login>/<project>.git
```

## What to know about the code

- `services/home-core/local/designs.py` is all of it; `app.py` lends it the share
  and the conversations, and `static/chat-canvas.js` draws it.
- The folder is the truth and the repository is only written from it. If the share
  does not answer, nothing is saved, and nothing is taken for deleted.
- If the git server does not answer, what was to be saved waits and is tried every
  ten minutes, and at the next answer.
- A file over 60 MB stays in the folder without versions.
- Moving the pin: run `test_designs.py` against an empty instance of the new one
  (`GIT_TRY=http://127.0.0.1:<port> GIT_TRY_PASSWORD=...`), never the live one.
