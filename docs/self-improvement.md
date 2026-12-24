# Self-improvement

For whoever builds the rest of this, or has to switch it off. It describes a
pipeline that reads what went wrong in the assistant's turns, proposes a fix,
proves the fix is better, and ships it -- and which parts of that are a model's
judgement and which are code that cannot be talked out of a rule.

**Status:** built -- the evidence (phase 1), collect and redact, the list of
repositories a fix may go to, asking Alfred to fix something, and the nightly
review (below). The improver's worktree and the gate are the plan.

## The shape

```
nightly, on the house        when a person asks, in the Programmer space      no model
collect -> redact     ->     evaluate: label, cluster, replay cases     ->    gate: paths, suites,
   (inbox)                   fix: one issue, one commit, in the repo          privacy, bench,
                             it belongs to                                    a person approves
Alfred, asked in chat  ->    (a request becomes an issue the same way)        -> deploy
          ^---------- did the issue come back in the next 7 days? -----------'
```

**Where the models run.** Every model step -- the nightly review, evaluating,
fixing, judging a fix -- runs in `opencode serve` on OpenCode **Go**, as a
Programmer run. `CLAUDE.md` allows Go for `opencode serve` and nothing else,
whoever starts the run: since 2026-12-05 that includes the 2am timer (a
household decision, taken knowing that unattended load is what Go's terms
police). What runs outside opencode stays off Go: collect and redact are code,
and no model call is made from the timer itself.
(Measured alternative, 2026-09-29: GPT-6 Sol on Zen, per token, would have
been about $10-20 a month for the same evaluation, unattended.)

The judge is the weak point of one model doing everything, and three things
cover it: it is a fresh session that never sees the fix, the diff or the
fixer's claim; its rubric is written from the issue before any fix exists; and
the gate, which is code, can refuse what the judge liked.

A model proposes and a model judges; code decides. The roadmap has the reason
("A coding harness behind the broker -- built, and removed"): *a prompt cannot
stop a tool the model holds*. Every rule that matters here -- which paths may
change, that the evaluator is not among them, that nothing deploys over a live
turn or a benchmark -- is enforced by the gate, not asked of the improver.

## The nightly review

Every night at 2am (`improve-review.timer`, installed with the Programmer):

1. **Collect and redact** yesterday, exactly as `improve collect` does, into
   the inbox.
2. **Code picks the evidence.** `collect.signals_of` flags a turn for a 👎, a
   Stop, a correction, a failed or looping run -- and, since 2026-11-30, for
   being slow *for what it was*: an `action` over 15 s (`slow_action`) or with
   five tool calls or more (`many_calls_action`). The only slow signal before
   was 90 s, so a fan and a lamp switched in 32 s and nine calls -- it worked,
   nobody complained -- was invisible.
3. **The Programmer writes it up, on Go.** The flagged turns, worst first (at
   most 20), and a day of counts go to the Programmer of the login in
   `assistant.improve.review.to`, as one run in `opencode serve` forced onto Go
   (`POST /improve/api/review`; the timer polls `GET .../review/<run>`). It may
   read the code and the logs to find causes, changes nothing, and ends with at
   most six issues in a fixed JSON shape: what happened, the likely cause, where
   a fix goes, a fix idea. Anything off the shape is dropped; turn ids it did
   not see are dropped. The run is a conversation of its own in that person's
   Programmer space, so it can be read. No reader, Go out (then the local model
   takes it, as for any Programmer turn), or a prose answer: the review still
   goes out, code only, and says why. Until 2026-12-05 this step ran on the
   Programmer's local model, because no timer was allowed Go.
4. **One request per cause, shown once it is a pattern** (`nightly.py`,
   since 2026-12-24). Until then every finding was a request of its own: 81 in
   a month, 44 of them open, none ever opened. Now a finding is evidence:
   - one with the cause of an open request, or of one closed in the last 30
     days, adds its night and its words to that request. A fixed one reopens if
     the night is after the fix, and its nights start again; a won't-fix stays
     closed, except to something severe;
   - the person is shown a request once it was seen on **three different
     nights**, or at once when it is severe (somebody could be harmed,
     something private reached the wrong person, something hard to undo was done
     unasked). Until then it is not in the chat or in their list of requests;
   - an open one with nothing new in **14 days** closes itself as `stale`. It is
     kept, and reopens with its history if the problem returns. One the person
     opened is theirs to close.

   On a night when something they are to be shown was seen again, one message
   goes to the chat of the login in `assistant.improve.review.to`: the
   summary and the whole list, most frequent first, five at most (a severe one
   is never left out), each with its card. Pressing a card opens the
   Programmer with the fix and every night it was seen written out. Nothing
   runs until then. No reader named: the report is written to
   `{paths.state}/improve/reviews/<day>.md` and goes nowhere; it is written
   there every night in any case.

   **How two findings are the same.** By the name of what failed -- the one
   tool the title names, else the one the review put in `subject` (believed
   only if its own turns used it) -- and the names must be equal. A title that
   names several, or none, is about a turn and not a tool: "slow, and no
   answer" is not `read_file`'s problem because that failed in it too. A model words the title anew every
   night, but `read_file` stays `read_file`. With nothing to name, the titles
   must share at least three words and half of all they have. This was chosen
   over asking a model whether two are alike, which answers differently from
   one night to the next and cannot be tested. The price is that two problems
   of one tool share a request; each night keeps its own title in it, so that
   can be seen.

`./home-stack improve group` puts the open nightly requests that already
exist together by the same rules: the oldest of a cause takes the others'
nights, and they close as `duplicate`. It prints the plan and changes nothing;
`--apply` carries it out through the portal, in one transaction. `--db <copy>`
plans for a copy.

```yaml
assistant:
  improve:
    review:
      to: "<login>"     # who gets the morning summary
```

By hand: `./home-stack improve review [--day D] [--no-model] [--dry-run]`.

## Phase 1: the evidence

Until 2026-09-29 the most useful facts about a turn were the least durable:
latency, failed calls and failed tools lived in the profiler's in-memory rings
(`nanobot/utils/profiling.py`), the runner's stop reason and its warnings --
DSML written as text, a skill block that resolved to nothing, an empty answer
retried, a refused action -- went only to the container log, which rolls over
in days, and the classifier's escalation fields were sent and dropped.

Now each usage report carries them, and HomeCore keeps them in `usage.db`
beside the bill:

| `token_usage` column | What |
|---|---|
| `stop_reason` | the runner's: `completed`, `max_iterations`, `repeated_tool_calls`, `tool_error`, `error`, `empty_final_response`, `bad_invocation` |
| `turn_id` | joins the rows one turn bills in parts -- an escalation reports the cheap attempt and then the answer, a plan reports each step |
| `latency_ms` | this row's part of the turn; NULL is "not reported" (older rows, the heartbeat), not instant |
| `call_errors`, `tool_errors`, `retry_wait_ms` | since the previous row of the same turn, so nothing is counted twice |
| `classifier_ms`, `escalated`, `escalated_from` | the routing's own numbers (`docs/routing.md`) |

`turn_events` holds what the runner noticed, as `(turn_id, code, n)`. The codes
are the whole vocabulary -- nothing a person wrote is ever in one:

| Code | Means |
|---|---|
| `parse:dsml` | DeepSeek's tool-call markup arrived as text and was rewritten |
| `parse:block_beside_calls`, `parse:block_unresolved`, `parse:block_no_call` | a skill-invocation block written as text: beside real calls, resolved to nothing, or the whole answer |
| `parse:dup_calls`, `parse:calls_ignored` | calls dropped as already run; calls under a finish reason that cannot carry them |
| `retry:empty`, `retry:finalize` | an empty answer retried; given up and forced to finish |
| `stop:repeated_tool_calls` | the loop guard fired |
| `llm:empty`, `llm:truncated`, `llm:fallback` | a completion with nothing in it; cut by `length`; answered by another model |
| `tool_error:<tool>` | a tool returned an error |
| `refused:whatsapp`, `refused:ask`, `refused:go_ahead`, `refused:read_only` | an action the runtime would not run, and why |
| `skill:no_code:<skill>`, `skill:bad_code:…`, `skill:timeout:…`, `skill:failed:…` | translating a skill call to Python failed |
| `context:repair`, `context:starved` | history repair failed; the system prompt filled the window |

A code is added with `note_event("…")` anywhere a turn runs; it lands on the
turn's profiler span and leaves with the next usage report. Codes are cleaned
to `[A-Za-z0-9_:.-]`, 80 characters, 40 per row, and age out with the rest of
`usage.db` (`USAGE_KEEP_DAYS`).

And a signal from the person. The runner's codes only see what the runtime
noticed, so an answer that ran cleanly and was simply wrong reads, from
there, as a success. Every answer in the chat now has 👍 and 👎 beside its
time, and a 👎 asks, optionally, what was wrong. `POST /chat/feedback` files it
on the answer in the portal's history, as `feedback: {rating, at, note}`,
where the question and the rest of the conversation already are. The answer
is found by its text and the nearest time rather than an id -- the page and
the server each file a reply with their own clocks, and only those two travel
with both. Stop (`interrupted`) and a fork (`branch_of`) were already there.

## Phase 2: collect and redact (built)

`./home-stack improve collect` (`deploy/improve/`), by default yesterday;
`--day`, `--days N`. It reads and never writes the house's records, and writes
one file per day to `{paths.state}/improve/inbox/` -- 0700, this user only.

- **collect** (`collect.py`) turns a day into episodes: each answer in the
  chat or a profession, joined to the usage rows its turn billed (an
  escalation's two rows are one episode), and every turn nobody reads in the
  chat -- events, background tasks -- from its usage alone. Each carries its
  **signals**: 👎, Stop, a correction or a rephrase within two minutes, a
  failing stop reason, failed calls or tools, an escalation, a slow answer,
  the runner's codes. Every episode with one is kept, and 8% of the rest
  (`--sample`), so the evaluator can say how often "no signal" is still wrong.
  A heartbeat is never sampled.
- **redact** (`redact.py`), before anything is written:
  1. the sanitizer's map (with the local rules) turns the household's names,
     logins and domains into the invented cast;
  2. e-mail addresses, private links and bare machine names (`box.home:5010`)
     become tokens, by shape;
  3. what the house knows about itself -- members and their relationships,
     logins, the family directory, saved places, WhatsApp contacts, e-mail
     accounts, the site's hosts, every credential in the env file --
     becomes a token, whole names and their parts, with or without accents;
  4. IPs, MACs, coordinates, phone numbers and long numbers, by shape;
  5. the local text model names what no list knows (a friend, a shop, a
     street), and code it offers -- a variable, a file, a call -- is kept:
     it identifies nobody and is what a technical failure is about.
  Tokens are `[persona-3f2a]`, keyed on `private/salt`, so one name is one
  token on every run and no table of real names is kept. Who asked is
  `member-xxxx`, the same way.
- **the guard** looks for every harvested value again, folded, in each
  finished episode, and withholds any that still has one; the run says how
  many, never which. On the first live run it withheld five of six, over a
  member's `whatsapp: true` harvested as a phone -- "true" is in every episode
  as JSON -- which is why flags are not harvested.

## Phase 3: evaluate, fix, judge (planned)

- **The evaluator** is an opencode agent (`deploy/host/opencode/agents/`)
  with no shell and no file tools: it reads the inbox and writes labels and
  issues through tools that serve only the redacted inbox. Hard signals
  override its verdict. It groups failures into issues and writes replay
  cases in `bench/cases.json`'s format, kept in state, not git.
- **Asking Alfred to fix something** (built). "The lights skill points to
  the wrong server -- fix it", said in the chat, goes through the
  `self-improve` skill: `request_fix(problem, context)` files the person's
  words and the facts Alfred had (`POST /improve/api/requests`, the portal's
  `improve.db`), and Alfred answers with a `:::goto` card carrying only the
  request's number and the conversation it started: filing it opens a new
  conversation in the person's Programmer and starts the investigation there
  at once, on opencode and the Go plan -- the person's own request, one run,
  in a space they are watching, which is what `CLAUDE.md` means by a person at
  the keyboard. The prompt is the person's words; what Alfred knew, marked as
  leads to check rather than facts (Alfred cannot read a skill's environment
  or code, and the first request here was built on exactly that kind of
  guess); where a fix may go (`repos.json`, the inbox); and the rules --
  investigate only, report the cause and the proposed fix, and ask; only after
  a yes, a setting is named rather than coded, code goes on a branch in a
  worktree, no deploy, no push. When it cannot start, the card opens the
  Programmer with the request in the input (`?improve=<id>`) instead, for the
  person to send. Only somebody whose
  Programmer runs on opencode may file one (anybody else is told why); only
  they can read it back; `request_fix` is not a read, so it is refused from
  WhatsApp and from another member's question like every acting skill, and
  the room assistant does not have the skill at all.
- **Where a fix belongs** is part of the issue, because it is not always this
  repository. `./home-stack improve repos` (built) lists where one may go, and
  keeps `{paths.state}/improve/repos.json` current on every collect: this
  checkout and its GitHub remote, and every plugin in `plugins:` that is a git
  repository, each with what it provides -- services, the assistant env it
  contributes (the lights skill is found by its `HOME_LIGHTS_API_URL`), and
  for the stack its skills. `assistant.improve.repos` adds others (`{name,
  path, about}`), `assistant.improve.exclude` leaves one out by name. A fix that is a setting (a URL, a model) is proposed as a change on
  the admin page, never written into code; a fix that only makes sense for
  this house goes to its plugin or its config, never here (`CLAUDE.md`,
  "Household data never enters git").
- **The fixer** (built) works in a git worktree, and code makes it. The
  Programmer may not run git that changes anything (`build_opencode_config`
  refuses branch, worktree, commit, and says why), so it calls
  `{paths.state}/improve/bin/improve`, a shim for `./home-stack improve`:
  `start <id> <repo>` makes a worktree of a repository from `repos.json` on
  branch `improve/<id>`, under `{paths.state}/improve/work/`; `commit <id>
  <repo> -m` commits there as the repository's owner, after refusing, for this
  stack, changes to `deploy/`, `admin/`, `secrets/`, `CLAUDE.md`, `home-stack`
  and the benchmark, a deleted test anywhere, and anything the sanitizer
  calls household data; `status <id>` lists what was made. That folder is the
  one the Programmer's config lets it reach besides its own workspace -- the
  live checkouts are not, and still stop the run on a permission it cannot
  be given. `publish <id> <repo>` and `deploy <id> <repo>` (`ship.py`) are
  the last two steps, which the Programmer runs only when the person says so
  in the request's conversation -- the household's decision on 2026-09-29,
  after the first fix sat committed with no way out. Publishing is a
  fast-forward of the repository's own checkout, never a merge, refused over
  somebody's uncommitted work or a checkout that moved on; a plugin's is then
  pushed to its remote, and this stack's never is (a pull request from the
  publishing clone, as `CLAUDE.md` says). Deploying deploys only what is
  published -- a plugin's services, or the stack services whose units the
  fix touched, then admin -- and refuses beside another deploy, during a
  benchmark, or from a stack checkout with uncommitted work.
  **What makes it careful** (2026-09-29, after a proposal that would have
  broken every skill call and an edit that inverted a recorded measurement):
  it reads `docs/MAP.md` (how Alfred is built, `deploy/improve/MAP.md`),
  `CLAUDE.md` and `lessons.md` (seeded from `lessons.seed.md`, then the
  household's; `improve lesson` adds) before proposing; it measures with
  `improve measure usage|stops|events|tools`; and `improve commit` refuses a
  change without a passing `improve test` run for exactly that diff, and --
  for a change to the assistant's own code or config -- without an
  `improve bench` run, before and after in the member's assistant container
  with the worktree's package first on the path, where no role fell more than
  one case. A run in which no case got an answer, or a role that scored zero
  before the change, counts as **the benchmark did not run**, with the reason
  (the model call's own error, usually), and does not pass: #74 compared 0 of
  13 with 0 of 13 for 45 minutes and was told no role got worse. What needs one
  is decided by path (`checks.touches_behaviour`): the assistant's package and
  config, less the parts of the package no turn loads -- the channels, the
  code broker, the web pages, the updater (`NOT_BENCHED`). The portal, the
  apps, the devices, the documents and the plugins never do. The benchmark's cases come from this checkout, and only totals and
  failing ids come back.
  **The rules** (`deploy/improve/RULES.md`, copied beside the map): what a
  proposal rests on, testing, approvals and data. The ones code can check are
  checked (`guard.py`): `improve commit` refuses a change that adds a real
  credential, a user-store login, e-mail or phone, or a key-shaped string --
  the publish gate's values, in every repository -- and a code change with no
  test; `improve publish` and `improve deploy` refuse unless the person asked
  for it in the fix request's own conversation: after the last commit, in
  words or as a yes to the Programmer asking about exactly that, or ahead of
  it ("Approving ahead", below).
  The same leak check guards the other way a model commits: the code
  broker's `commit`, which the Programmer's `commit_changes` and Alfred's
  `commit` both go through for a project. The broker is not given the values:
  the deployer writes salted hashes of them each deploy
  (`build_leak_guard`, into `{paths.config}/leak-guard`, mounted read-only),
  and the broker hashes the words of what is staged against them, plus the
  key shapes, and resets the index on a refusal (`code_broker/leaks.py`).
  A plain `git commit` is refused in the Programmer's shell, and Alfred's own
  containers do not mount the projects.
  **One task, one Programmer conversation.** Every fix request opens a
  Programmer conversation of its own -- its own opencode session, worktree
  and history -- even when the same Alfred chat asked for another a minute
  ago, because that is the only way to follow which change belongs to which
  request. (From 2026-09-29 to 09-30 requests from one chat continued one
  conversation; two fixes then shared one session and one scroll.) What the
  person types inside a request's conversation stays in its session. The chat
  a request came from is still recorded, from the runtime and never the model:
  the exec tool gives a skill `NANOBOT_SESSION_KEY` from the turn's own span
  (pi's skills get it too), and the skill sends it as the request's `origin`.
  A request from the same conversation is a duplicate only when it is the
  same problem again; `publish_fix` without a number means the latest request
  from the conversation it is asked in.
  A Programmer conversation can no longer be turned into a request (the
  "Make it a fix request" button was removed on 2026-11-28). Conversations
  converted before then still open as theirs, locked on Alfred himself: their
  opening reads "made from this conversation", which the page and the
  guard still recognise, and their origin is `programmer:<conv>`.
  In the Programmer's project selector, **🛠 Alfred (mejoras)** is the project
  that is not a repository (`IMPROVE_PROJECT`, `alfred-self`): chosen, each
  turn carries the tool and its rules instead of "checkout this project", and
  `improve list` shows the person's requests, their worktrees and whether
  each is committed or published -- so "publish the lights fix" works in any
  conversation, not only the request's own. A fix request's conversation is
  always on it, shown locked; the server applies it there whatever the page
  sends. It appears for whoever has an opencode Programmer.
  Found by the first live request: the investigation read
  `repos.json`, opencode asked permission for it, and the portal aborted the
  turn, as it does for any ask nobody can answer.
- **The judge** is a fresh session: blind A/B of the replay cases against
  the baseline, three runs each, rubric from the issue.

The gate is code: allowed paths (never `deploy/`, `admin/`, the manifest, the
bench, or `deploy/improve/` itself), no loosened assertion, the service
suites, `sanitize.py --check` and `publish_check.py` on the branch, the
standing benchmark within its measured noise, the prompt's token count, and the
judge's verdict. Then a person approves, and the deploy follows `CLAUDE.md`'s
rules: a clean checkout, no deploy running, no assistant mid-turn, no
benchmark, one change per deploy, admin last.

## Approving ahead

On 2026-12-19 the person said "Deploy", then "Commit, publish and deploy
automatically if it passes", then "Yes, publish and deploy" before a fix went
out: only what was said after the commit counted. Now their own message that
says to publish or deploy also stands for the request's **next** commit
(`guard.ahead`), when all of this holds:

- it was said less than **six hours** ago. A fix's suites and one benchmark,
  before and after, took 45 minutes that day; twice that and a wait for the
  card still fits, and a yes said in the evening does not ship something the
  next morning;
- it is one commit. A second one asks again;
- the tests of that exact commit passed, and for a change to the assistant its
  benchmark (`checks.unproven`). A change no suite covers asks again;
- every file it changes was named, by path, in what the Programmer had written
  in the conversation *before* they said it. Otherwise the refusal lists the
  others, and the Programmer asks.

"Deploy" includes publishing, since only what is published can be deployed;
"publish" does not include deploying. "Wait", "not yet" and the like take it
back. The only condition read as part of an approval is the one the code
checks ("if it passes", "when it is done"); any other ("if Mora agrees",
"tomorrow"), and any question, is not an approval.

**Who said it.** The portal stamps a message `typed`, with its own clock, when
it came from the person's signed-in page, and only then: their assistant
reaches the same routes with a token of its own and gets no stamp, nor does
the nightly review, a delivered report, or a request's opening message. Text
in quotes, quoted lines and code is dropped before the words are read. Tapping
an answer Alfred offered counts as sending those words: the button shows them.
A publish asked for in the ordinary chat (`publish_fix`) carries the person's
own last message from that chat, and counts only if that message asks for it
-- and names the number, when it was the assistant that chose the request --
for a fix already committed, never ahead.

A message typed while the Programmer is working is filed when its turn comes,
stamped with when it was said. Until 2026-12-24 it was filed nowhere, so an
approval given during the work could not be found at all.

What this does not cover: the Programmer's shell runs as the household's user
and can reach Docker. The rules above stop a model that follows its tools, not
one that rewrites the portal's files.

Nothing here pushes. Commits are generic by construction, and publishing
stays the person's (`CLAUDE.md`, "Publishing").
