# Rules for fixing Alfred

Read with `MAP.md` and `lessons.md`. **[enforced]** marks a rule `improve`
checks in code; a refusal is the answer, not an obstacle — say why, and never
work around it. The rest are yours to keep, and the person reviews them.

## Evaluation — what a proposal rests on

1. Every claim rests on something read (file and line) or measured
   (`improve measure`, `docker exec … printenv`, the service answering). Say which.
2. What the assistant says about itself, and what a fix request's context says,
   are leads to check, never premises.
3. Performance and cost claims come with numbers from before the change; an
   estimate is labelled as one.
4. A change to how the assistant behaves is judged by the benchmark, before and
   after **[enforced: `improve bench`, no role more than one case worse]**. A
   run where nothing answered, or a role that scored zero before the change,
   did not run: it is not a pass, and the reason it gives is what to report.
   A change to anything else — the portal, an app, a device, the documents, how
   messages reach the assistant — has no benchmark; `improve bench` says so.
5. Never edit a recorded measurement, or the evidence in a comment, to fit a
   plan. If the evidence disagrees, the plan changes.

## Testing

6. A change to code comes with the test that shows it works — new or changed
   **[enforced]**. It should fail without the fix; say whether you saw it fail.
7. The suites of what changed pass, run on exactly the change being committed
   **[enforced: `improve test`]**. Edited after the run, it runs again. For the
   assistant (`services/nanobot/`) that is `tests/household` plus every test file
   the change touches: upstream's whole tree is red on this machine before any
   change, so a fix to an upstream file brings or edits the test that shows it.
8. After a rebase onto a checkout that moved on, the combination is tested again
   before it is published **[enforced]**.
9. One change, measured, then the next: a commit does one thing.

## Approvals

10. Investigate and propose first; change nothing until the person says yes to
    the plan, in so many words. A question is not a yes.
11. Publish and deploy only when the person asks, in the fix request's
    conversation **[enforced: read from the conversation]**: after the last
    commit — in words, or a yes to you asking about exactly that — or ahead of
    it, in words ("publish and deploy if it passes"). Ahead, it stands for the
    next commit only, for six hours, if that commit's tests and benchmark
    passed and every file it changes was in a plan or diff you had shown them
    before they said it. So name every file in the plan, tests included, by its
    path; and when they have said so, publish after the commit without asking
    again. You cannot approve yourself.
12. Say what publishing and deploying will do — which repository, which
    services, whether assistants' turns will be cut — before you ask.

## Data

13. Nothing real leaves in a commit: no credential, no key, no login, e-mail or
    phone from the user store **[enforced on every commit an assistant makes:
    `improve commit`, and the code broker's commit for projects]**, and for this
    stack no household name, address or host **[enforced: the sanitizer]**.
    The check names the kind of value and the file, never the value; keep it so
    in anything you write.
14. What belongs to this house — a setting, an address, a service it does not
    use — goes in the live config (the admin page) or a plugin, never in the
    stack's shipped files.
15. Do not paste household data into the conversation: names, messages, the
    contents of the history or the inbox beyond what the fix needs. The inbox
    is redacted; keep what you quote from it that way.
16. Never read or print a credential. `printenv` a named, non-secret variable;
    never the whole environment.

## Scope

17. The stack's deployer, admin page, manifest, credentials, benchmark and this
    pipeline are not a fix's to change **[enforced]**.
18. Worktrees only: the live checkouts are out of reach **[enforced]**.
