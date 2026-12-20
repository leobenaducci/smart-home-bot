// The Programmer's fence on omp: the rules OpenCode enforces with its
// `permission` block, enforced here with a `tool_call` handler instead, since
// omp has no permission system of its own and runs every call it is given.
//
// The rules are not written here. The deployer renders guard.json from the same
// list it gives OpenCode (PROGRAMMER_BASH_RULES and the external_directory
// allow list in deploy/deploy.py), and this file only applies them, so the two
// harnesses cannot drift apart.
//
// A refusal comes back to the model as a failed tool call carrying the reason.
// That is what OpenCode's `deny` does too, and it is deliberate: a refusal the
// model can read is one it can explain to the person, where a hung turn is not.
//
// Measured 2026-11-28 with Strata Coder: refused `read /etc/hostname`, the model
// ran `cat /etc/hostname` next. So paths in a shell command are checked as well
// as the file tools' own, which OpenCode's external_directory also does.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

type Rules = { bash: Record<string, string>; allow: string[]; system: string[]; home: string };

const CONFIG: Rules = (() => {
  try {
    return JSON.parse(readFileSync(process.env.GUARD_CONFIG || "", "utf8"));
  } catch {
    // No rules is no shell, rather than a shell with no rules.
    return { bash: { "*": "deny" }, allow: [], system: [], home: "" };
  }
})();

const glob = (p: string) =>
  new RegExp("^" + p.replace(/[.+?^${}()|[\]\\]/g, "\\$&").replace(/\*/g, "[\\s\\S]*") + "$");
const BASH: [RegExp, string, string][] =
  Object.entries(CONFIG.bash || {}).map(([p, a]) => [glob(p), a, p]);

const under = (p: string, roots: string[]) =>
  roots.some(r => p === r || p.startsWith(r.endsWith("/") ? r : r + "/"));
const expand = (p: string) => (p === "~" || p.startsWith("~/") ? CONFIG.home + p.slice(1) : p);
const allowed = (p: string, cwd: string) => under(resolve(cwd, expand(p)), CONFIG.allow || []);

const OUTSIDE = (p: string) =>
  `refused: ${p} is outside your workspace. Work in the checkout you were given; ` +
  "if you need something outside it, say so instead of looking for another way in.";
const GIT =
  "refused: git that moves a branch, writes a commit or talks to a remote goes through " +
  "the alfred tools (create_branch, commit_changes, push_branch, merge_branch, pull_project).";

// Every path a file tool names. omp's `edit` has no path argument: the file is
// named in the header of each hunk of its `input`, `[path#hash]`.
function toolPaths(input: any): string[] {
  const out: string[] = [];
  for (const k of ["path", "file", "filePath", "file_path", "cwd", "workdir", "dir", "directory"])
    if (typeof input?.[k] === "string" && input[k]) out.push(input[k]);
  if (Array.isArray(input?.paths)) for (const p of input.paths) if (typeof p === "string") out.push(p);
  if (typeof input?.input === "string")
    for (const m of input.input.matchAll(/^\[([^\]#\n]+)#/gm)) out.push(m[1]);
  return out;
}

// Absolute and home-relative paths in a command line. Relative ones resolve
// inside the checkout and are fine by construction.
function commandPaths(cmd: string): string[] {
  const out: string[] = [];
  for (const m of cmd.matchAll(/(?:^|[\s=<>'"(:;&|`])((?:\/|~\/|~(?=[\s;&|)'"]|$))[^\s;&|'")<>`]*)/g))
    out.push(m[1]);
  return out;
}

function bashRule(cmd: string): [string, string] {
  let action = "allow", rule = "*";
  for (const [re, a, p] of BASH) if (re.test(cmd)) { action = a; rule = p; }  // last match wins, as OpenCode
  return [action, rule];
}

// A command line is judged one simple command at a time. The rules are globs
// over the whole string, so `cd repo && git branch -a` matched `*git branch*`
// and the exact read-only spellings (`git branch -a`) could never apply behind
// a `cd`. Splitting can only add refusals, never remove one: a denied pattern
// still sits inside whichever piece holds it, and an allow is an exact string
// that only a piece by itself can equal. Quotes are not parsed -- a separator
// inside one makes extra, odder pieces, which fails safe.
function bashVerdict(cmd: string): [string, string] {
  // `2>&1` holds a lone `&`; take the descriptor redirects out before splitting.
  const bare = cmd.replace(/\s*\d*>&\d+/g, "").replace(/\s+2>\/dev\/null/g, "");
  for (const piece of bare.split(/&&|\|\||[;|&\n]/)) {
    const one = piece.trim();
    if (!one) continue;
    const [action, rule] = bashRule(one);
    if (action === "deny") return [action, rule];
  }
  return bashRule("");
}

export default function (pi: any) {
  pi.on("tool_call", async (event: any, ctx: any) => {
    const cwd: string = ctx?.cwd || process.cwd();
    const input = event?.input || {};
    for (const p of toolPaths(input)) if (!allowed(p, cwd)) return { block: true, reason: OUTSIDE(p) };
    if (event?.toolName === "bash" && typeof input.command === "string") {
      const cmd: string = input.command;
      const [action, rule] = bashVerdict(cmd);
      if (action === "deny")
        return { block: true, reason: /git|GIT_/.test(rule) ? GIT : `refused by this house's rules (${rule}).` };
      for (const p of commandPaths(cmd)) {
        const abs = resolve(cwd, expand(p));
        if (!under(abs, CONFIG.allow || []) && !under(abs, CONFIG.system || []))
          return { block: true, reason: OUTSIDE(p) };
      }
    }
    return undefined;
  });
}
