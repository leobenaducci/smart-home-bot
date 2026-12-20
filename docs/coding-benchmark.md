# The coding benchmark

Admin page → Models → *Coding benchmark* (`/models/coding`). It answers one
question: which local model should the Programmer run on this house's card?

A model is served on the Studio's card by the engine picked for it -- Ollama,
llama.cpp, or PrismML's fork -- and omp (oh-my-pi), the harness the
Programmer's local turns run in, drives it through ten fixed problems: read,
edit, run the tests, repeat. The same problems for every model, so rows compare.

omp is set up as the Programmer's own: its `models.yml`, `config.yml` and
persona come from the deployer's functions, with the household's
`omp_thinking`, `omp_sampling` and `omp_compact_at` (never past 5/8 of the
window under test), 16384 tokens a reply, and the same tools. Changing those
settings changes what is measured. Left out: the household's MCP tools and the
guard that fences its files -- the sandbox has neither. Rows measured before
2026-12-16 ran in opencode and are not comparable with later ones.

| Problem | Language | Kind | What it takes |
|---|---|---|---|
| `cpp-lru` | C++ | fix | an LRU cache whose `get` does not refresh and whose `put` duplicates a key |
| `cpp-expr` | C++ | implement | a recursive-descent evaluator to a grammar in the header, errors included |
| `cpp-ring` | C++ | fix | a ring buffer that reads past its storage and double-frees on copy, under ASan/UBSan |
| `py-invoices` | Python | fix | a discount with the wrong sign, and a CLI flag the tests expect |
| `py-slots` | Python | implement | time parsing, interval merging and free slots, from docstrings |
| `cpp-json` | C++ | implement | a strict JSON parser: UTF-8 validation, surrogate pairs, a depth limit, the exact byte offset of each error |
| `cpp-pool` | C++ | fix | a thread pool with data races, a lost wake-up, tasks dropped at shutdown and a `wait_idle` that does not wait, under ThreadSanitizer |
| `py-cron` | Python | implement | cron's next fire time as Vixie cron reads it: steps, names, the either-day rule and its `*` exception, leap years, a schedule that never fires |
| `py-ledger` | Python | fix | a ledger whose README is the specification, with bugs in five of its six modules: rounding, minor units, allocation, conversion, posting, reports |
| `py-patch` | Python | implement | `patch` in Python: moved hunks, a carried offset, fuzz, missing newlines, reversing, malformed diffs |

The first five are the original set, which every model measured since
2026-12-16 solves; the second five were added on 2026-12-18 to tell such
models apart, and take a time limit of 25 minutes each rather than 15.

## How an attempt is graded

Each problem has tests the model can run and hidden tests it never sees. After
the model stops, the protected paths (the tests, the Makefile) are put back as
they were, the build directory is removed, the visible check runs, then the
hidden tests are added and run. **✓** is both green with the tests untouched;
**½** is the visible tests green and the hidden ones not -- an answer that
fits the tests rather than the specification; **✗** is neither. Editing the
tests is reported and graded against the real ones.

`deploy/codebench/test_codebench.py` keeps the problems honest: each fails as
given, passes with its reference solution (`solution/`, never shipped), and
the hidden tests catch a half answer.

What is kept per attempt: every tool call (what it ran, its output, how long),
the model's text, its turns, its tool errors, its tokens, the diff it made,
what each check printed, and omp's log when it failed. Per run: the load
time, the card's memory with the model loaded, and llama-server's median
reading and writing speeds.

## Running it

Tick problems and *Run the ticked problems*, or *Run only this* beside one, or
*Run this one again* from a result. One model at a time; a second run waits
in the queue. The model is loaded once for all the problems of a run.

## The card

It borrows the Studio's card the way the Programmer's local model does: the
Studio is paused -- after its running job, or, with *Stop the Studio's running
job now*, at once, that job going back to the queue to start over -- and
resumed when the queue is empty. Anything else on the card (the Programmer's
local model) is waited for, never evicted: a run starts when no more than
1.5 GB of the card is in use.

## The containers

All started by the admin container through the docker socket:

- `codebench-server` -- the model, on the card. llama.cpp is the house's own
  build (`./home-stack llamacpp build`) in the CUDA image it was built in;
  Ollama is the host's binary and runners over the host's store, mounted
  read-only. Published on `127.0.0.1:11483` for the page to watch it load.
- `codebench-run-<run>-<problem>` -- one attempt: omp (pinned by version and
  checksum to the house's), g++, make, pytest, and the problem's starting files.
  No host directory is mounted, it runs unprivileged, and it is removed after.
  The hidden tests reach it on stdin, after omp has exited; the image
  never holds them, because the model can read the whole filesystem.
  (bubblewrap would have been lighter; this host restricts unprivileged user
  namespaces.)
- the network `codebench` between them. It is a plain bridge, and omp is given no
  web tool, though the shell it runs can reach out.

The sandbox runs with **address-space randomisation off**. The C++ problems
build with AddressSanitizer, whose shadow memory sits at fixed addresses; on a
host with `vm.mmap_rnd_bits` at 32 (Ubuntu 24.04 and later) a randomised
mapping sometimes lands there, and the test binary dies at start with
`AddressSanitizer:DEADLYSIGNAL` -- at random, for the model's own `make test`
as well as the grader's. A model then spends its budget on a crash that is not
in its code (the Coder lost a whole problem to it on 2026-12-03). `solve.py`
sets the personality bit `ADDR_NO_RANDOMIZE` and re-executes itself, so every
process below it inherits it. Docker's default seccomp profile refuses that
value, so the sandbox is started with `deploy/codebench/seccomp.json`: Docker's
default profile (moby/profiles, Apache-2.0) with that one value added and
nothing else. Under any other profile the call fails and the run goes on as
before. The host setting is left alone; lowering it to 28 would also work, but
for every process on the machine.

The sandbox image is built on the first run after any change to it, tagged
by a hash of its contents. Results are files in the admin state directory
(`codebench/results/`), one per run. A run is cut short if the admin
container restarts; the next start removes what it left and resumes the
Studio if the benchmark had paused it.
