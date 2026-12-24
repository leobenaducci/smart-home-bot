// The Programmer's fence on omp: what OpenCode enforces with its `permission`
// block, enforced here with a `tool_call` handler instead, since omp runs every
// call it is given.
//
// The rules are not written here. The deployer renders guard.json from
// PROGRAMMER_SHELL and the directory lists in deploy/deploy.py, the same source
// OpenCode's permission block is rendered from. This file reads a command the
// way the shell would and applies those rules to what it does: which program
// runs, with which arguments, on which files. It used to search the text for
// anything like a path, and 47 of 69 recorded refusals were a sed address, a
// URL or a sentence.
//
// A refusal comes back to the model as a failed tool call carrying the reason,
// so the reason says what to do instead. Where a command cannot be read with
// certainty it is refused: that costs one rephrasing.
//
// What this is not: a sandbox. A program the project builds and runs can open
// any file this account can. The guard stops the direct route and the obvious
// ways around it; the account is the boundary (docs/opencode-programmer.md).
import { execFileSync } from "node:child_process";
import { readFileSync, readdirSync, readlinkSync, realpathSync, statSync } from "node:fs";
import { basename, dirname, resolve } from "node:path";

type Shell = Record<string, string[]>;
type Rules = { shell: Shell; allow: string[]; system: string[]; home: string; member: string };

const CONFIG: Rules | null = (() => {
  try {
    const c = JSON.parse(readFileSync(process.env.GUARD_CONFIG || "", "utf8"));
    return c?.shell?.git_read && Array.isArray(c.allow) ? c : null;
  } catch {
    return null;   // no rules is no shell, rather than a shell with no rules
  }
})();
const RULE = (k: string): string[] => CONFIG?.shell[k] || [];
const ALLOW = CONFIG?.allow || [];
const SYSTEM = CONFIG?.system || [];
const HOME = CONFIG?.home || "";

const OUTSIDE = (p: string) =>
  `refused: ${p} is outside your workspace. Work in the checkout you were given; ` +
  "if you need something outside it, say so instead of looking for another way in.";
const GIT =
  "refused: git that moves a branch, writes a commit or sends to a remote goes through " +
  "the alfred tools (create_branch, commit_changes, push_branch, merge_branch, pull_project).";
const SERVICE = (what: string) =>
  `refused: ${what} changes something the household is using right now. Deploying goes through ` +
  "deploy_project or `improve deploy`; for anything else, say what is needed and let the person do it.";
const SECRET = "refused: that prints credentials. To see whether one is set, use `test -n \"$NAME\"`.";
const UNCLEAR = (why: string) =>
  `refused: ${why}, so this command cannot be checked. Write it out plainly.`;
const HIDDEN = "refused: the benchmark's answer key is not yours to read.";

class Refused extends Error {}
const refuse = (why: string): never => { throw new Refused(why); };

// --- paths ---------------------------------------------------------------------

// Inside a word: a value not known (a variable, a substitution), a loop variable
// known to be one plain path component, and `$!`, the shell's own last job.
// SET: a credential in the environment, which `test -n` may ask about and nothing may print.
const ANY = "\0", PART = "\x01", JOB = "\x02", SET = "\x03";
const under = (p: string, roots: string[]) =>
  roots.some(r => p === r || p.startsWith(r.endsWith("/") ? r : r + "/"));
const VAGUE = /[\0\x01\x02*?[\]{}]/;

// An absolute path split into what is certain and whether anything vague follows.
function lexical(p: string): { sure: string; vague: boolean; full: string } {
  const parts: string[] = [];
  for (const c of p.split("/")) {
    if (!c || c === ".") continue;
    if (c !== "..") { parts.push(c); continue; }
    if (parts.length && parts[parts.length - 1].includes(ANY))
      refuse(UNCLEAR("a path climbs out of a directory named by a variable"));
    parts.pop();
  }
  const at = parts.findIndex(c => VAGUE.test(c));
  return { sure: "/" + (at < 0 ? parts : parts.slice(0, at)).join("/"), vague: at >= 0, full: "/" + parts.join("/") };
}

// Where a path really is: links followed as far as it exists.
function real(p: string): string {
  let rest = "";
  for (let at = p; ; at = dirname(at)) {
    try { return (realpathSync(at) + rest).replace(/\/+$/, "") || "/"; } catch { /* not there yet */ }
    if (at === "/") return p;
    rest = "/" + basename(at) + rest;
  }
}
const REAL_OK = [...ALLOW, ...SYSTEM].map(real).concat(ALLOW, SYSTEM);

// A path whose first directory this machine does not have reads nothing and
// cannot be created: `/menu/api` in a grep is a route, not a file.
const ROOTS = new Set(["bin", "boot", "dev", "etc", "home", "lib", "lib64", "media", "mnt", "opt",
  "proc", "root", "run", "sbin", "srv", "sys", "tmp", "usr", "var"]);
try { for (const d of readdirSync("/")) ROOTS.add(d); } catch { /* the list above stands */ }

// /proc is read for a process's state, never for its environment or its view of
// the disk (`/proc/self/root/etc/passwd` is /etc/passwd).
const procOk = (p: string) =>
  /^\/proc\/(?:self|thread-self|\d+|[\0*])\/(?:task\/[^/]+\/)?(?:task|comm|stat|statm|status|wchan|maps|smaps_rollup|limits|io|sched|cgroup|cmdline)$/.test(p) ||
  /^\/proc\/(?:self|\d+|[\0*])\/task$/.test(p) || /^\/proc\/(?:cpuinfo|meminfo|loadavg|uptime|version|stat|sys\/[\w/.-]+)$/.test(p);

type How = { write?: boolean; deep?: boolean; exec?: boolean };
type World = {
  path(p: string, cwd: string, how: How): void;   // throws Refused
  container: string;                               // "" on the host
  exists(root: string): boolean;                   // is this first directory there at all
};

const host: World = {
  container: "",
  exists: root => ROOTS.has(root),
  path(p, cwd, how) {
    if (/^~[^/]/.test(p)) refuse(OUTSIDE(p));
    if (p === "~" || p.startsWith("~/")) p = HOME + p.slice(1);
    const { sure, vague, full } = lexical(p.startsWith("/") ? p : `${cwd}/${p}`);
    if (hidden(full)) refuse(HIDDEN);
    if (full.startsWith("/proc/")) { if (!procOk(full) || how.write) refuse(OUTSIDE(p)); return; }
    if (/^\/dev\/tty(?:USB|ACM)[^/]*$/.test(full)) return;      // a board on the desk
    if (!under(sure, ALLOW) && !(under(sure, SYSTEM) && (!how.write || sure.startsWith("/dev/"))))
      refuse(OUTSIDE(show(p)));
    // A link in the checkout that points out of it. A program is exempt: a
    // venv's python is a link to wherever python lives.
    if (!how.exec && !under(real(sure), REAL_OK)) refuse(OUTSIDE(show(p)));
  },
};
const show = (p: string) => p.replace(/[\0\x01\x02]/g, "…");

// The answer key, by any spelling: a glob that could name it counts.
function hidden(p: string): boolean {
  return RULE("hidden").some(h => {
    const want = h.split("/"), got = p.split("/").filter(Boolean).slice(-want.length);
    return got.length === want.length && got.every((c, i) => {
      if (!VAGUE.test(c)) return c === want[i];
      if (i < want.length - 1 && /^[\0*]+$/.test(c)) return got[want.length - 1] === want[want.length - 1];
      const re = c.replace(/[.+^$()|\\]/g, "\\$&").replace(/[\0\x01*]/g, ".*").replace(/\?/g, ".")
        .replace(/\{([^}]*)\}/g, (_, x) => `(?:${x.replace(/,/g, "|")})`);
      try { return !/^\.\*$/.test(re) && new RegExp(`^${re}$`).test(want[i]); } catch { return true; }
    });
  });
}

// --- a container's files are judged by where they really are ---------------------

const docker = (...args: string[]) =>
  execFileSync("docker", args, { encoding: "utf8", timeout: 5000, stdio: ["ignore", "pipe", "pipe"] });

function containerWorld(name: string): { world: World; workdir: string } {
  let mounts: { Source: string; Destination: string }[] = [], workdir = "/", missing = false;
  try {
    const [m, w] = docker("inspect", "-f", "{{json .Mounts}}\n{{json .Config.WorkingDir}}", name).trim().split("\n");
    mounts = JSON.parse(m) || [];
    workdir = JSON.parse(w) || "/";
  } catch (e: any) {
    if (!/No such (?:object|container)/i.test(String(e?.stderr || e))) refuse(UNCLEAR(`docker did not say what ${name} mounts`));
    missing = true;   // the command fails by itself, which says more than a refusal
  }
  const closed = mounts.filter(m => {
    try { host.path(m.Source || "/", "/", {}); return false; } catch { return true; }
  });
  const world: World = {
    container: name,
    exists: () => true,
    path(p, cwd, how) {
      if (p.startsWith("~")) refuse(UNCLEAR("~ depends on who runs it inside the container"));
      const { sure, vague, full } = lexical(p.startsWith("/") ? p : `${cwd}/${p}`);
      if (hidden(full)) refuse(HIDDEN);
      if (full.startsWith("/proc/")) { if (!procOk(full) || how.write) refuse(OUTSIDE(p)); return; }
      if (how.write && !under(sure, ["/tmp", "/dev/null", "/dev/stdout", "/dev/stderr"]))
        refuse(SERVICE(`writing ${show(p)} inside ${name}`));
      for (const m of closed) {
        if (under(sure, [m.Destination]))
          refuse(`refused: ${show(p)} in ${name} is the household's data, not the service's code.`);
        if (under(m.Destination, [sure]) && (vague || how.deep))
          refuse(`refused: ${show(p)} in ${name} holds the household's data (${m.Destination}). ` +
            "Name the directory you want, or give find -xdev.");
      }
    },
  };
  return { world: missing ? { ...world, path() {} } : world, workdir };
}

// --- reading a command line --------------------------------------------------------

type Word = { t: string; q: boolean };              // its text, and whether any of it was quoted
type Redir = { op: string; to: Word; body?: string };
type Cmd = { words: Word[]; redirs: Redir[]; pipe: boolean };   // pipe: it feeds the next one
type Scope = { world: World; cwd: string; vars: Map<string, string>; wrote: Map<string, string>;
  flows: boolean; depth: number };                 // flows: its output becomes somebody's argument

const ENV_SECRET = /TOKEN|SECRET|PASSW|API_?KEY|_KEY$|CREDENTIAL|PRIVATE/i;

class Reader {
  i = 0;
  s: string;
  sc: Scope;
  constructor(s: string, sc: Scope) { this.s = s; this.sc = sc; }

  // The text up to the bracket that closes the one just opened.
  balanced(open: string, close: string): string {
    const from = this.i, ends: string[] = [];
    for (let depth = 1; this.i < this.s.length; this.i++) {
      const c = this.s[this.i];
      if (c === "\\") { this.i++; continue; }
      if (c === "#" && close === ")" && /\s/.test(this.s[this.i - 1])) {   // a comment's apostrophe opens nothing
        while (this.i + 1 < this.s.length && this.s[this.i + 1] !== "\n") this.i++;
        continue;
      }
      // Nor does a heredoc's: its text runs to its own end line.
      const doc = c === "<" && this.s[this.i - 1] !== "<" ? /^<<-?[ \t]*(['"]?)([\w.-]+)\1/.exec(this.s.slice(this.i, this.i + 80)) : null;
      if (doc) { ends.push(doc[2]); this.i += doc[0].length - 1; continue; }
      if (c === "\n" && ends.length) {
        for (const end of ends.splice(0)) for (;;) {
          let nl = this.s.indexOf("\n", this.i + 1); if (nl < 0) nl = this.s.length;
          const line = this.s.slice(this.i + 1, nl);
          this.i = nl;
          if (line.trim() === end || nl >= this.s.length) break;
          if (line.startsWith(end + close)) { this.i = nl - line.length - 1 + end.length; break; }
        }
        continue;
      }
      if (c === "'" ) { this.i = this.s.indexOf("'", this.i + 1); if (this.i < 0) break; continue; }
      if (c === '"') {
        for (this.i++; this.i < this.s.length && this.s[this.i] !== '"'; this.i++) if (this.s[this.i] === "\\") this.i++;
        continue;
      }
      if (c === open) depth++;
      else if (c === close && !--depth) return this.s.slice(from, this.i++);
    }
    return refuse(UNCLEAR("a bracket or quote is not closed"));
  }

  variable(name: string): string {
    if (name === "!") return JOB;
    if (this.sc.vars.has(name)) return this.sc.vars.get(name)!;
    if (/^\d+$|^[@*#?$-]$/.test(name)) return ANY;
    if (ENV_SECRET.test(name)) return SET;
    if (!this.sc.world.container) {
      if (name === "PWD") return this.sc.cwd;
      if (name === "HOME") return HOME;
      if (process.env[name] !== undefined) return process.env[name]!;
    }
    // Not set as far as anyone knows: `$X/etc/passwd` is then /etc/passwd.
    return ANY + ANY;
  }

  // After a `$`: what it stands for, running anything inside it through the rules.
  dollar(): string {
    const c = this.s[this.i];
    if (c === "(") {
      if (this.s[this.i + 1] === "(") {
        this.i++;
        const sum = this.balanced("(", ")");
        for (const m of sum.matchAll(/\$\(([^()]*)\)/g)) run(m[1], { ...this.sc, flows: true });
        return ANY;
      }
      this.i++;
      run(this.balanced("(", ")"), { ...this.sc, vars: new Map(this.sc.vars), flows: true });
      return ANY;
    }
    if (c === "{") {
      this.i++;
      const inside = this.balanced("{", "}");
      const m = /^([A-Za-z_]\w*|[\d@*#?$!-])(?:(:?[-=+?])([\s\S]*))?$/.exec(inside);
      if (m && m[2]?.endsWith("+")) { this.expand(m[3]); return ANY; }
      if (m && m[2]) {
        const other = this.expand(m[3]);
        return this.sc.vars.has(m[1]) ? this.sc.vars.get(m[1])! : other || ANY;
      }
      if (m) return this.variable(m[1]);
      const name = /[A-Za-z_]\w*/.exec(inside)?.[0] || "";
      if (!inside.startsWith("#") && ENV_SECRET.test(name) && !this.sc.vars.has(name)) refuse(SECRET);
      this.expand(inside.replace(/^[#!]?\w*/, ""));
      return ANY;
    }
    const m = /^(?:[A-Za-z_]\w*|[\d@*#?$!-])/.exec(this.s.slice(this.i));
    if (!m) return "$";
    this.i += m[0].length;
    return this.variable(m[0]);
  }

  // Text where only `$`, backticks and backslashes mean anything: a "..." or a heredoc.
  expand(text: string): string {
    const r = new Reader(text, this.sc);
    let out = "";
    while (r.i < text.length) {
      const c = text[r.i++];
      if (c === "\\" && r.i < text.length) { const n = text[r.i++]; out += '$`"\\\n'.includes(n) ? (n === "\n" ? "" : n) : c + n; }
      else if (c === "$") out += r.dollar();
      else if (c === "`") out += r.backtick();
      else out += c;
    }
    return out;
  }

  backtick(): string {
    let inside = "";
    for (; this.i < this.s.length && this.s[this.i] !== "`"; this.i++) {
      if (this.s[this.i] === "\\" && "`$\\".includes(this.s[this.i + 1])) this.i++;
      inside += this.s[this.i];
    }
    if (this.i++ >= this.s.length) refuse(UNCLEAR("a backtick is not closed"));
    run(inside, { ...this.sc, vars: new Map(this.sc.vars), flows: true });
    return ANY;
  }

  word(): Word {
    let t = "", q = false;
    while (this.i < this.s.length) {
      const c = this.s[this.i];
      if (/[\s;&|()]/.test(c)) break;
      if ((c === "<" || c === ">") && this.s[this.i + 1] === "(") {       // <(command)
        this.i += 2; run(this.balanced("(", ")"), { ...this.sc, flows: true }); t += ANY; continue;
      }
      if (c === "<" || c === ">") break;
      this.i++;
      if (c === "'") {
        const end = this.s.indexOf("'", this.i);
        if (end < 0) refuse(UNCLEAR("a quote is not closed"));
        t += this.s.slice(this.i, end); this.i = end + 1; q = true;
      } else if (c === '"') {
        const from = this.i;
        for (; this.i < this.s.length && this.s[this.i] !== '"'; this.i++) {
          if (this.s[this.i] === "\\") this.i++;
          else if (this.s.startsWith("$(", this.i)) { this.i += 2; this.balanced("(", ")"); this.i--; }
        }
        if (this.i >= this.s.length) refuse(UNCLEAR("a quote is not closed"));
        t += this.expand(this.s.slice(from, this.i++)); q = true;
      } else if (c === "\\") { if (this.s[this.i] !== "\n") t += this.s[this.i] ?? ""; this.i++; q = true; }
      else if (c === "`") t += this.backtick();
      else if (c === "$" && this.s[this.i] === "'") {                      // $'\x2fetc'
        this.i++;
        let raw = "";
        for (; this.i < this.s.length && this.s[this.i] !== "'"; this.i++) {
          if (this.s[this.i] === "\\") raw += this.s[this.i++];
          raw += this.s[this.i];
        }
        this.i++; q = true;
        t += raw.replace(/\\(x[\da-fA-F]{1,2}|u[\da-fA-F]{1,4}|[0-7]{1,3}|[\s\S])/g, (_, e) =>
          /^[xu]./.test(e) ? String.fromCharCode(parseInt(e.slice(1), 16)) :
          /^[0-7]/.test(e) ? String.fromCharCode(parseInt(e, 8)) : ({ n: "\n", t: "\t", r: "\r" } as any)[e] ?? e);
      } else if (c === "$" && this.s[this.i] === '"') { /* $"..." is "..." */ }
      else if (c === "$") t += this.dollar();
      else t += c;
    }
    return { t, q };
  }

  // The simple commands in order. Each is judged as it is read, so a `cd` or an
  // assignment is in force for what follows it.
  each(judge: (c: Cmd, before: Cmd[]) => void) {
    let cmd: Cmd = { words: [], redirs: [], pipe: false };
    const line: Cmd[] = [];                         // this pipeline so far
    const open: { r: Redir; end: string; strip: boolean; raw: boolean }[] = [];
    const queue: { c: Cmd; before: Cmd[] }[] = [];
    const finish = (pipe: boolean) => {
      if (cmd.words.length || cmd.redirs.length) {
        cmd.pipe = pipe;
        queue.push({ c: cmd, before: [...line] });
        if (pipe) line.push(cmd); else line.length = 0;
      } else if (!pipe) line.length = 0;
      cmd = { words: [], redirs: [], pipe: false };
      // A heredoc's text comes after its line, so its command waits for it; and
      // a pipeline is judged whole, since what `echo` prints matters only when
      // something reads it.
      if (!open.length && !pipe) flush();
    };
    const flush = () => { for (const { c, before } of queue.splice(0)) judge(c, before); };
    while (this.i < this.s.length) {
      const c = this.s[this.i], two = this.s.slice(this.i, this.i + 2);
      if (c === "\n") {
        this.i++;
        for (const h of open.splice(0)) {
          const lines: string[] = [];
          for (;;) {
            if (this.i >= this.s.length) break;
            let nl = this.s.indexOf("\n", this.i); if (nl < 0) nl = this.s.length;
            let ln = this.s.slice(this.i, nl); this.i = nl + 1;
            if (h.strip) ln = ln.replace(/^\t+/, "");
            if (ln === h.end) break;
            lines.push(ln);
          }
          h.r.body = lines.join("\n");
          if (!h.raw) h.r.body = this.expand(h.r.body);
        }
        if (cmd.words.length || cmd.redirs.length || !line.length) finish(false); else flush();
      } else if (c === "\\" && this.s[this.i + 1] === "\n") this.i += 2;
      else if (/\s/.test(c)) this.i++;
      else if (c === "#") { while (this.i < this.s.length && this.s[this.i] !== "\n") this.i++; }
      else if (two === "((" && !cmd.words.length) { this.i++; this.i++; this.balanced("(", ")"); this.i++; }
      else if (two === "&>" || two === ">&" || two === "<&" || c === ">" || c === "<") {
        if ((c === "<" || c === ">") && this.s[this.i + 1] === "(") { cmd.words.push(this.word()); continue; }
        // `2>` : the digit was read as a word of its own.
        const last = cmd.words[cmd.words.length - 1];
        if (last && !last.q && /^\d+$/.test(last.t) && /\d/.test(this.s[this.i - 1] || "")) cmd.words.pop();
        const op = /^(?:&>>|&>|<<<|<<-|<<|<>|>>|>\||>&|<&|>|<)/.exec(this.s.slice(this.i))![0];
        this.i += op.length;
        while (/[ \t]/.test(this.s[this.i] || "")) this.i++;
        const from = this.i, to = this.word();
        if (this.i === from) refuse(UNCLEAR("a redirection names nothing"));
        const r: Redir = { op, to };
        cmd.redirs.push(r);
        if (op === "<<" || op === "<<-") open.push({ r, end: to.t, strip: op === "<<-", raw: to.q });
      } else if (two === "&&" || two === "||") { this.i += 2; finish(false); }
      else if (c === "|") { this.i += two === "|&" ? 2 : 1; finish(true); }
      else if (c === ";" || c === "&") { this.i++; finish(false); }
      else if (c === "(" || c === ")") {
        // `name()` opens a function; a bare ( or ) is a subshell. Either way what
        // is inside is judged like the rest, and a cd in it is taken to last,
        // which only ever adds refusals... unless it hides one, so the
        // directory is put back when the subshell ends.
        this.i++;
        if (c === "(" && cmd.words.length === 1 && this.s[this.i] === ")") { this.i++; cmd.words = []; continue; }
        if (c === "(") { finish(false); const inner = this.balanced("(", ")"); run(inner, { ...this.sc, vars: new Map(this.sc.vars) }); }
        else finish(false);                          // `pattern)` in a case
      } else cmd.words.push(this.word());
    }
    finish(false);
    flush();
  }
}

function run(script: string, sc: Scope) {
  if (sc.depth > 8) refuse(UNCLEAR("it is nested too deep"));
  // One object for the whole line, so a cd carries on to the next command.
  const mine: Scope = { ...sc, depth: sc.depth + 1 };
  new Reader(script, mine).each((c, before) => judge(c, before, mine));
}

// --- what each command does ----------------------------------------------------------

const SHELLS = new Set(["sh", "bash", "dash", "zsh", "ksh", "ash"]);
const CODE = /^(?:python[\d.]*|node|nodejs|bun|deno|perl|ruby|php|lua[\d.]*|pypy3?)$/;
const base = (w?: Word) => (w ? basename(w.t) : "");

// Program text in another language, or a sentence: only what is certainly a path
// on this machine counts, and only spellings that certainly start something.
function scan(text: string, sc: Scope, code: boolean) {
  if (RULE("hidden").some(h => text.includes(h))) refuse(HIDDEN);
  if (RULE("flags").some(f => text.includes(f))) refuse("refused: install into the project's own venv (.venv, uv), not into the account.");
  for (const m of text.matchAll(/\bfile:\/\/(\/[^\s"'<>)]*)/g)) sc.world.path(m[1], sc.cwd, {});
  const plain = text.replace(/\b[a-zA-Z][\w+.-]*:\/\/[^\s"'<>)]*/g, " ");
  for (const m of plain.matchAll(/(?:^|[\s"'`(=,:;[<>&|{])((?:~\/|\/)[^\s"'`()=,;<>&|{}\]]*)/g)) {
    const first = m[1].split("/").filter(Boolean)[0];
    if (m[1].startsWith("~/") || (first && (sc.world.container ? ROOTS.has(first) || code : sc.world.exists(first) || (VAGUE.test(first) && /\w/.test(first)))))
      sc.world.path(m[1], sc.cwd, { deep: true });
  }
  if (!code) return;
  for (const m of plain.matchAll(/["'`]((?:[\w.-]+\/)*\.\.\/[^"'`\s]*)["'`]/g)) sc.world.path(m[1], sc.cwd, {});
  if (/(?:walk|listdir|scandir|glob|Path|chdir|open|readdir\w*|cwd=)\(?\s*r?["']\/["']/.test(plain)) refuse(OUTSIDE("/"));
  if (/expanduser\(|Path\.home\(|homedir\(/.test(plain)) refuse(OUTSIDE("~"));
  if (/environ\s*\)|environ\.(?:items|copy|values)|process\.env\s*[);]|\/proc\/\w+\/environ/.test(plain)) refuse(SECRET);
  starts(plain, true);
  // In a service's own container the program can load the service and ask it
  // for anything, so only a look at versions and modules passes.
  if (sc.world.container && /\b(?:open|connect|read\w*|Path|glob|walk|listdir|environ|getenv|exec|eval|system|popen|subprocess|requests|urlopen|load\w*|__import__|import_module)\b|import\s+(?:app|main|server|sqlite3|shutil)\b/.test(plain))
    refuse(`refused: a program inside ${sc.world.container} can reach the household's data. Read its code in the repository, or its log.`);
}

// The names in "never" that are not also ordinary words: `at`, `halt`.
const PLAIN_NAME = /^(?:sudo|doas|pkexec|runuser|systemd-run|nsenter|machinectl|loginctl|busctl)$/;

// Text that would start, stop or replace something the family is using.
function starts(text: string, git: boolean) {
  const verbs = (k: string) => RULE(k).map(v => v.replace(/[-]/g, "\\-")).join("|");
  const gap = "[\"',\\s\\[\\]]+(?:-[^\\s\"',]+[\"',\\s]+(?:[^\\s\"',;|&-]+[\"',\\s]+)?)*?";
  const hit = (re: string) => new RegExp(re).exec(text)?.[0].replace(/["',\s[\]]+/g, " ").trim();
  const found =
    hit(`(?:^|[^\\w./-])(?:${RULE("never").filter(v => PLAIN_NAME.test(v)).join("|")})(?=["',\\s])`) ||
    hit(`\\b(?:docker|podman|docker-compose)${gap}(?:(?:compose|container|image|system|volume|network|service|stack)${gap})?(?:${verbs("docker_deny")})\\b`) ||
    hit(`\\bsystemctl${gap}(?:${verbs("systemctl_deny")})\\b`) ||
    hit(`\\bhome-stack${gap}(?:${verbs("home_stack_deny")})\\b`) || hit("[\\w./-]*deploy/deploy\\.py\\b");
  if (found) refuse(SERVICE(`\`${found}\``));
  if (git && hit(`\\bgit${gap}(?:${verbs("git_deny")})\\b`)) refuse(GIT);
}

// Every path a plain argument can be carrying: itself, `--x=/path`, `-I/path`,
// `@/path`, `a:/path`. A URL carries none, unless it is file://.
function argument(w: string, sc: Scope, how: How = {}) {
  if (/[\s]/.test(w)) { scan(w, sc, false); starts(w, true); return; }
  if (/file:\/\//.test(w)) scan(w, sc, false);
  const text = w.replace(/[a-zA-Z][\w+.-]*:\/\/\S*/g, "");
  const opt = /^-{1,2}[\w-]*?([/~].*)$/.exec(text)?.[1];
  const pieces = new Set([...(text.startsWith("-") ? [] : [text]), ...text.split(/[=,;@:]/), ...(opt ? [opt] : [])]);
  for (const p of pieces) place(p, sc, how, p === text);
}

// One path, if it is one.
function place(p: string, sc: Scope, how: How = {}, whole = true) {
  if (!p || p.startsWith("-") || p === JOB) return;
  if (p.startsWith(ANY + ANY)) p = p.slice(2) || ANY;             // a variable nobody set
  if (p.startsWith("/")) {
    const first = p.split("/").filter(Boolean)[0] || "";
    if (first && first !== ".." && first !== "." && !VAGUE.test(first) && !sc.world.exists(first)) return;
    return sc.world.path(p, sc.cwd, how);
  }
  if (p.startsWith("~")) return p === "~" || /^~[\w/+-]/.test(p) ? sc.world.path(p, sc.cwd, how) : undefined;
  if (p.startsWith(ANY)) {                                         // `$X/..`: X itself was judged where it was set
    if (/(?:^|\/)\.\.(?:\/|$)/.test(p)) refuse(UNCLEAR("a path climbs out of a directory named by a variable"));
    return;
  }
  if (whole || /(?:^|\/)\.\.(?:\/|$)/.test(p)) sc.world.path(p, sc.cwd, how);
}

const isOpt = (t: string) => t.startsWith("-") && t !== "-";

// Splits off options; `takes` names the ones followed by a value of their own.
function options(args: Word[], takes: string[]): { opts: [string, string][]; rest: Word[] } {
  const opts: [string, string][] = [];
  let i = 0;
  for (; i < args.length && isOpt(args[i].t); i++) {
    const t = args[i].t;
    if (t === "--") { i++; break; }
    if (takes.includes(t)) opts.push([t, args[++i]?.t ?? ""]);
    else { const eq = t.indexOf("="); opts.push(eq > 0 ? [t.slice(0, eq), t.slice(eq + 1)] : [t, ""]); }
  }
  return { opts, rest: args.slice(i) };
}

// Programs whose arguments are another command, and the options they take values for.
const WRAPPERS: Record<string, string[]> = {
  command: [], builtin: [], exec: ["-a"], nohup: [], time: ["-f", "-o"], nice: ["-n"], setsid: [], chronic: [],
  ionice: ["-c", "-n", "-p"], stdbuf: ["-i", "-o", "-e"], timeout: ["-s", "-k", "--signal", "--kill-after"],
  xargs: ["-I", "-n", "-P", "-d", "-L", "-s", "-a", "-E"], "xvfb-run": ["-s", "-n"], catchsegv: [], unbuffer: [],
  taskset: [], flock: ["-w", "-E"], strace: ["-o", "-e", "-p", "-s"], ltrace: ["-o", "-e", "-p"], busybox: [],
};
const RESERVED = new Set(["if", "then", "else", "elif", "do", "while", "until", "!", "{", "time", "coproc"]);

function judge(c: Cmd, before: Cmd[], sc: Scope) {
  let words = c.words;
  while (words.length && !words[0].q && RESERVED.has(words[0].t)) words = words.slice(1);
  if (words.length && !words[0].q && ["}", "fi", "done", "esac", "]]"].includes(words[0].t)) words = words.slice(1);

  // Assignments in front: remembered, and judged as what they may be used for.
  while (words.length && /^[A-Za-z_]\w*\+?=/.test(words[0].t)) {
    assign(words[0].t, sc);
    words = words.slice(1);
  }
  for (const r of c.redirs) {
    if (r.op.startsWith("<<") || (r.op.endsWith("&") && /^[\d-]+$/.test(r.to.t))) continue;
    const write = r.op !== "<" && r.op !== "<&";
    if (/^\/dev\/(?:tcp|udp)\//.test(r.to.t)) refuse(OUTSIDE(r.to.t));
    place(r.to.t, sc, { write });
    if (write && !VAGUE.test(r.to.t)) sc.wrote.set(resolve(sc.cwd, r.to.t), said(words, c));
  }
  if (!words.length) return;
  if (!["test", "[", "[["].includes(words[0].t) && [...words, ...c.redirs.map(r => r.to)].some(w => w.t.includes(SET)) ||
      c.redirs.some(r => r.body?.includes(SET))) refuse(SECRET);
  command(words, c, before, sc);
}

function assign(text: string, sc: Scope) {
  if (text.includes(SET)) refuse(SECRET);
  const eq = text.indexOf("="), name = text.slice(0, eq).replace(/\+$/, ""), value = text.slice(eq + 1);
  if (/^GIT_/.test(name) && !["GIT_DIR", "GIT_WORK_TREE", "GIT_TERMINAL_PROMPT", "GIT_OPTIONAL_LOCKS"].includes(name)
      && !(/PAGER$/.test(name) && ["cat", "less", ""].includes(value))) refuse(GIT);
  if (["LD_PRELOAD", "BASH_ENV", "PROMPT_COMMAND", "DOCKER_HOST"].includes(name)) refuse(UNCLEAR(`${name} changes what runs`));
  if (/\s/.test(value)) scan(value, sc, false); else argument(value, sc);
  sc.vars.set(name, value);
}

// What a command prints, when its own text says so: echo, printf, a heredoc.
function said(words: Word[], c: Cmd): string {
  const n = base(words[0]);
  const here = c.redirs.filter(r => r.body !== undefined || r.op === "<<<").map(r => r.body ?? r.to.t).join("\n");
  return n === "echo" || n === "printf" ? words.slice(1).map(w => w.t).join(" ") : here;
}

function script(text: string, sc: Scope) { run(text, { ...sc, vars: new Map(sc.vars) }); }

// A shell script run by its path: what was just written to it, or what is on disk.
function scriptFile(p: string, sc: Scope) {
  if (sc.world.container || VAGUE.test(p)) return;
  const at = resolve(sc.cwd, p), body = sc.wrote.get(at);
  if (body !== undefined) return script(body, sc);
  let text = "";
  try { if (statSync(at).size < 262144) text = readFileSync(at, "utf8"); } catch { /* not there: it fails by itself */ }
  // Its words, not its every path: a project's own build script is the project's.
  if (/\.(?:ba|z)?sh$/.test(p) || /^#!.*\b(?:ba|z|da)?sh\b/.test(text))
    starts(text.replace(/^\s*#.*$/gm, "").replace(/\bsudo\b/g, "command"), false);
}

function command(words: Word[], c: Cmd, before: Cmd[], sc: Scope) {
  const name = words[0].t, n = basename(name), args = words.slice(1), ts = args.map(w => w.t);
  if (name.startsWith(ANY) && (!name.includes("/") || VAGUE.test(n))) refuse(UNCLEAR("the program to run is a variable"));
  if (name.includes("/")) { place(name, sc, { exec: true }); scriptFile(name, sc); }
  if (RULE("never").includes(n)) refuse(SERVICE(`\`${n}\``));
  if (RULE("flags").some(f => ts.includes(f))) refuse("refused: install into the project's own venv (.venv, uv), not into the account.");
  if (/^(?:ba|z|da|k|a)?sh$/.test(n) || SHELLS.has(n)) return shell(args, c, before, sc);
  if (sc.world.container && !CONTAINER_OK.has(n) && !CODE.test(n) && !WRAPPERS[n])
    refuse(`refused: inside a running service only reading is allowed, and \`${n}\` is not a reading command here.`);

  // What it prints is an argument or a script to whoever reads it.
  const text = said(words, c);
  if (text && (sc.flows || c.pipe)) scan(text, sc, false);

  if (WRAPPERS[n]) {
    const { opts, rest } = options(args, WRAPPERS[n]);
    if (n === "command" && opts.some(([o]) => /^-[vV]$/.test(o))) return;
    for (const [, v] of opts) if (v) argument(v, sc);
    let after = rest;
    if (n === "timeout" || n === "taskset") after = rest.slice(1);
    if (n === "flock") { place(rest[0]?.t || "", sc); after = rest.slice(1); if (after[0]?.t === "-c") return script(after[1]?.t || "", sc); }
    if (after.length) command(after, { ...c, words: after }, before, sc);
    return;
  }
  if (n === "env") {
    let i = 0;
    for (; i < args.length; i++) {
      const t = ts[i];
      if (/^[A-Za-z_]\w*=/.test(t)) assign(t, sc);
      else if (t === "-u" || t === "-C" || t === "--chdir") { if (t !== "-u") chdir(ts[i + 1] || "", sc); i++; }
      else if (t.startsWith("-S") || t === "--split-string") refuse(UNCLEAR("env -S hides the command"));
      else if (!isOpt(t)) break;
    }
    if (i >= args.length) refuse(SECRET);
    return command(args.slice(i), { ...c, words: args.slice(i) }, before, sc);
  }
  if (n === "watch") { const { rest } = options(args, ["-n", "--interval"]); return script(rest.map(w => w.t).join(" "), sc); }
  if (n === "eval") { if (ts.join(" ").startsWith(ANY)) refuse(UNCLEAR("eval runs a variable")); return script(ts.join(" "), sc); }
  if (n === "source" || n === ".") { place(ts[0] || "", sc, { exec: true }); return scriptFile(ts[0] || "", sc); }
  if (n === "trap") return script(ts[0]?.startsWith("-") ? "" : ts[0] || "", sc);

  switch (n) {
    case "cd": case "pushd": return chdir(ts.filter(t => !/^-[LPe@]+$/.test(t))[0] ?? (n === "cd" ? "~" : "."), sc);
    case "for": case "select": {
      const list = ts.slice(ts.indexOf("in") + 1);
      if (ts.includes("in")) for (const t of list) argument(t, sc);
      const plain = ts.includes("in") && list.every(t => t && !/[\0\x01\x02/*?[\]{}~]|\.\./.test(t));
      sc.vars.set(ts[0], plain ? PART : ANY);
      return;
    }
    case "case": case "function": case "return": case "exit": case "shift": case "true": case "false": case ":":
    case "break": case "continue": case "wait": case "jobs": case "disown": case "sleep": case "type": case "which": case "whereis": case "man": case "help": case "unset": return;
    case "read": case "mapfile": case "readarray": for (const t of ts) if (/^[A-Za-z_]\w*$/.test(t)) sc.vars.set(t, ANY); return;
    case "export": case "declare": case "typeset": case "local": case "readonly": case "set":
      if (!ts.length || (n !== "set" && ts.every(t => /^-\w*p\w*$/.test(t)))) refuse(SECRET);
      for (const t of ts) if (/^[A-Za-z_]\w*\+?=/.test(t)) assign(t, sc);
      return;
    case "printenv":
      if (!ts.filter(t => !isOpt(t)).length || ts.some(t => ENV_SECRET.test(t))) refuse(SECRET);
      return;
    case "alias": for (const t of ts) script(t.slice(t.indexOf("=") + 1), sc); return;
    case "echo": case "printf": case "cat": case "tee":
      if (n === "tee") { for (const t of ts) if (!isOpt(t)) { place(t, sc, { write: true }); if (!VAGUE.test(t)) sc.wrote.set(resolve(sc.cwd, t), text || (before.length ? said(before[before.length - 1].words, before[before.length - 1]) : "")); } return; }
      if (n === "cat") break;
      // Printed text is only text, unless something reads it (above). A glob
      // in it lists names, though.
      for (const w of args) if (!w.q && /^[/~]/.test(w.t) && VAGUE.test(w.t)) argument(w.t, sc);
      return;
    case "test": case "[": case "[[": case "expr":
      for (const t of ts) if (/^[/~]/.test(t)) place(t, sc);
      return;
    case "grep": case "egrep": case "fgrep": case "zgrep": case "rg": case "ag": case "ack": return grep(n, ts, sc);
    case "sed": return sed(ts, sc);
    case "awk": case "gawk": case "mawk": case "nawk": return awk(ts, sc);
    case "jq": case "yq": return jq(ts, sc);
    case "find": case "fd": return find(args, c, sc);
    case "git": return git(ts, sc);
    case "docker": case "podman": case "docker-compose": return dockerCmd(n === "docker-compose" ? [{ t: "compose", q: false }, ...args] : args, c, before, sc);
    case "systemctl": {
      const verb = ts.find(t => !isOpt(t));
      if (verb && !RULE("systemctl_read").includes(verb)) refuse(SERVICE(`\`systemctl ${show(verb)}\``));
      return;
    }
    case "service": if (ts[1] !== "status") refuse(SERVICE("`service`")); return;
    case "journalctl": if (ts.some(t => /^--(?:vacuum|rotate|flush|sync|relinquish)/.test(t))) refuse(SERVICE("`journalctl`")); break;
    case "crontab": if (ts.join(" ") !== "-l") refuse(SERVICE("`crontab`")); return;
    case "ollama": if (ts[0] && !["list", "ls", "ps", "show", "--version", "-v", "help"].includes(ts[0])) refuse(SERVICE("`ollama`")); return;
    case "gh": {
      const [what, verb] = ts.filter(t => !isOpt(t));
      if (what === "api" ? ts.some(t => /^-[XfF]|^--(?:method|field|raw-field|input)/.test(t)) :
          what && !["list", "view", "status", "diff", "checks", "watch"].includes(verb || what)) refuse(GIT);
      break;
    }
    case "home-stack": case "deploy.py": return homeStack(n, ts);
    case "kill": case "pkill": case "killall": return kill(n, ts, sc);
    case "curl": case "wget": if (sc.world.container) containerFetch(ts, sc); break;
    case "ssh": case "scp": case "sftp": case "mosh": case "rsync":
      if (n !== "rsync" || ts.some(t => /^[^/\s]+:/.test(t) && !isOpt(t)))
        refuse("refused: another machine, or this one by another door, is outside your workspace.");
      break;
    case "ln": for (const t of ts) if (!isOpt(t)) place(t, sc); return;
  }
  if (CODE.test(n)) return program(n, args, c, before, sc);
  tail(args, c, before, sc);
  // `-m "what changed"` is a sentence about paths, not a list of them.
  const says = n === "improve" ? ["-m", "--message"] : [];
  const deep = (n === "ls" && ts.some(t => /^-[a-zA-Z]*R|^--recursive$/.test(t))) || n === "du" || n === "tree";
  const write = ["rm", "mv", "cp", "touch", "mkdir", "rmdir", "chmod", "chown", "truncate", "install", "dd"].includes(n);
  let paths = 0;
  for (let i = 0; i < args.length; i++) {
    if (says.includes(ts[i])) { i++; continue; }
    if (!isOpt(ts[i])) paths++;
    argument(ts[i], sc, { deep, write: write && n !== "cp" && !isOpt(ts[i]) });
  }
  if (deep && !paths) sc.world.path(".", sc.cwd, { deep });
}

function chdir(to: string, sc: Scope) {
  if (to === "-") { sc.cwd = sc.cwd + "/" + PART; return; }        // back to one already judged
  if (to.startsWith(ANY)) {
    if (to.startsWith(ANY + ANY)) refuse(UNCLEAR("cd goes to a variable nobody set here"));
    place(to, sc); sc.cwd = ALLOW[0] + "/" + ANY; return;
  }
  sc.world.path(to, sc.cwd, {});
  if (to === "~" || to.startsWith("~/")) to = HOME + to.slice(1);
  sc.cwd = lexical(to.startsWith("/") ? to : `${sc.cwd}/${to}`).full;
}

// Something after the first word that is itself a program worth judging:
// `uv run git push`, `parallel docker restart ::: x`.
function tail(args: Word[], c: Cmd, before: Cmd[], sc: Scope) {
  for (let i = 0; i < args.length; i++) {
    const n = basename(args[i].t);
    const verb = args.slice(i + 1).map(w => w.t).find(t => !isOpt(t));
    if ((RULE("never").includes(n) && PLAIN_NAME.test(n)) || (verb && ["docker", "podman", "systemctl", "home-stack", "deploy.py"].includes(n)) ||
        (n === "git" && verb && RULE("git_deny").includes(verb)) || (SHELLS.has(n) && args[i + 1]?.t.startsWith("-")))
      return command(args.slice(i), { ...c, words: args.slice(i) }, before, sc);
  }
}

function shell(args: Word[], c: Cmd, before: Cmd[], sc: Scope) {
  const { opts, rest } = options(args, ["-o", "-O", "--rcfile", "--init-file"]);
  for (const [, v] of opts) if (v) argument(v, sc);
  if (opts.some(([o]) => /^-[a-zA-Z]*c[a-zA-Z]*$/.test(o))) {
    if (!rest.length || rest[0].t.startsWith(ANY)) refuse(UNCLEAR("the script is in a variable"));
    return script(rest[0].t, sc);
  }
  if (opts.some(([o]) => o === "--version" || o === "--help")) return;
  if (rest.length && rest[0].t !== "-") {
    place(rest[0].t, sc, { exec: true });
    if (sc.world.container) refuse(UNCLEAR("a script inside the container runs unseen"));
    for (const w of rest.slice(1)) argument(w.t, sc);
    if (/\bhome-stack$|\bdeploy\.py$/.test(rest[0].t)) return homeStack(basename(rest[0].t), rest.slice(1).map(w => w.t));
    return scriptFile(rest[0].t, sc);
  }
  // It reads its commands: from a heredoc, or from what is piped into it.
  const here = said([], c);
  if (here) return script(here, sc);
  const file = c.redirs.find(r => r.op === "<");
  if (file) return scriptFile(file.to.t, sc);
  const from = before[before.length - 1], text = from ? said(from.words, from) : "";
  if (!text || !["echo", "printf", "cat"].includes(base(from.words[0]))) refuse(UNCLEAR("a shell reads its commands from a pipe"));
  script(text, sc);
}

function program(n: string, args: Word[], c: Cmd, before: Cmd[], sc: Scope) {
  const takesCode = /^python|^pypy/.test(n) ? /^-[a-zA-Z]*c$/ : n === "php" ? /^-r$/ : /^(?:-[a-zA-Z]*[eEp]|--eval|--print|eval)$/;
  for (let i = 0; i < args.length; i++) {
    const t = args[i].t;
    if (takesCode.test(t)) { scan(args[i + 1]?.t || "", sc, true); for (const w of args.slice(i + 2)) argument(w.t, sc); return; }
    if (/^python|^pypy/.test(n) && /^-c./.test(t)) { scan(t.slice(2), sc, true); return; }
    if (t === "-m") {
      if (sc.world.container && !["pip", "json.tool"].includes(args[i + 1]?.t)) refuse(UNCLEAR("a module inside the container runs unseen"));
      for (const w of args.slice(i + 2)) argument(w.t, sc);
      return;
    }
    if (isOpt(t)) { argument(t, sc); continue; }
    if (t === "-") break;
    place(t, sc, { exec: true });                                  // the script itself
    if (sc.world.container) refuse(UNCLEAR("a script inside the container runs unseen"));
    if (/^(?:deploy\.py|home-stack)$/.test(basename(t))) return homeStack(basename(t), args.slice(i + 1).map(w => w.t));
    const wrote = sc.wrote.get(resolve(sc.cwd, t));
    if (wrote) scan(wrote, sc, true);
    for (const w of args.slice(i + 1)) argument(w.t, sc);
    return;
  }
  const from = before[before.length - 1];
  const text = said([], c) || (from ? said(from.words, from) : "");
  if (text) scan(text, sc, true);
  else if (from && !args.length) refuse(UNCLEAR(`${n} reads its program from a pipe`));
}

function grep(n: string, ts: string[], sc: Scope) {
  const short = n === "rg" ? /^-[a-zA-Z]*[efgtTmABCjM]$/ : /^-[a-zA-Z]*[efmABCdD]$/;
  const long = ["--regexp", "--file", "--max-count", "--after-context", "--before-context", "--context", "--glob",
    "--type", "--include", "--exclude", "--exclude-dir", "--color", "--label", "--iglob"];
  let pattern = ts.some(t => /^-[a-zA-Z]*[ef]|^--(?:regexp|file|files)\b/.test(t)), paths = 0;
  const deep = ["rg", "ag", "ack"].includes(n) || ts.some(t => /^-[a-zA-Z]*[rR]|^--recursive|^--dereference-rec/.test(t));
  for (let i = 0; i < ts.length; i++) {
    const t = ts[i];
    if (t === "--") continue;
    if (/^--(?:pre|hostname-bin)\b/.test(t)) refuse(UNCLEAR("the search runs a program of its own"));
    if (isOpt(t)) {
      if (/^--file=|^--exclude-from=/.test(t)) argument(t, sc);
      if (short.test(t) || long.includes(t)) { i++; if (/^-[a-zA-Z]*f$|^--file$/.test(t)) place(ts[i] || "", sc); }
      continue;
    }
    if (!pattern) { pattern = true; continue; }
    paths++;
    argument(t, sc, { deep });
  }
  if (deep && !paths) sc.world.path(".", sc.cwd, { deep });
}

function sed(ts: string[], sc: Scope) {
  let program = false;
  const check = (s: string) => {
    for (const m of s.matchAll(/(?:^|[;{}\n\d$/!])\s*[rRwW]\s+([^\s;}]+)/g)) place(m[1], sc, { write: true });
    if (/(?:^|[;{}\n])\s*(?:\d+|\$|\/[^/]*\/)?\s*e(?:\s|$)|(?:^|[;{}\n\s])s([^\w\s\\])(?:(?!\1)[\s\S])*\1(?:(?!\1)[\s\S])*\1[gpiImM\d]*e/.test(s))
      refuse(UNCLEAR("sed runs a program of its own"));
  };
  const inPlace = ts.some(t => /^-[a-zA-Z]*i|^--in-place/.test(t));
  const given = ts.some(t => /^-[nErsz]*[ef]$|^--(?:expression|file)/.test(t));
  for (let i = 0; i < ts.length; i++) {
    const t = ts[i];
    if (/^-[nErsz]*e$|^--expression$/.test(t)) { check(ts[++i] || ""); continue; }
    if (/^--expression=/.test(t)) { check(t.slice(13)); continue; }
    if (/^-[nErsz]*f$|^--file$/.test(t)) { place(ts[++i] || "", sc); continue; }
    if (isOpt(t)) continue;
    if (!given && !program) { program = true; check(t); continue; }
    argument(t, sc, { write: inPlace });
  }
}

function awk(ts: string[], sc: Scope) {
  let program = ts.some(t => t === "-f");
  for (let i = 0; i < ts.length; i++) {
    const t = ts[i];
    if (t === "-F" ) { i++; continue; }
    if (t === "-v" || t === "-f") { argument(ts[++i] || "", sc); continue; }
    if (isOpt(t)) continue;
    if (program) { argument(t, sc); continue; }
    program = true;
    // Only its strings can name a file or a command; /.../ is a pattern.
    const strings = [...t.matchAll(/"((?:[^"\\]|\\.)*)"/g)].map(m => m[1]);
    if (/\bsystem\s*\(|\|\s*(?:getline|"|&)|"\s*\|\s*getline/.test(t)) {
      for (const s of strings) script(s, sc);
      if (/\bsystem\s*\((?!\s*")|\|\s*(?!\||getline|&|")\w/.test(t)) refuse(UNCLEAR("awk runs a command it builds"));
    }
    for (const s of strings) if (/^[/~]|(?:^|\/)\.\.\//.test(s)) argument(s, sc, { write: />\s*"/.test(t) && !/^\/dev\//.test(s) });
  }
}

function jq(ts: string[], sc: Scope) {
  let filter = ts.some(t => t === "-f" || t === "--from-file");
  for (let i = 0; i < ts.length; i++) {
    const t = ts[i];
    if (t === "--arg" || t === "--argjson") { i += 2; continue; }
    if (t === "--slurpfile" || t === "--rawfile") { place(ts[i + 2] || "", sc); i += 2; continue; }
    if (t === "--indent" || t === "--tab") { if (t === "--indent") i++; continue; }
    if (isOpt(t)) continue;
    if (!filter) { filter = true; if (/\$ENV\b|\benv\b/.test(t)) refuse(SECRET); continue; }
    argument(t, sc);
  }
}

function find(args: Word[], c: Cmd, sc: Scope) {
  const ts = args.map(w => w.t);
  let i = 0, paths = 0;
  while (/^-(?:[HLP]|O\d|D)$/.test(ts[i] || "")) i++;
  const deep = !ts.some(t => t === "-xdev" || t === "-mount");
  for (; i < ts.length && !/^[-(!]/.test(ts[i]); i++, paths++) argument(ts[i], sc, { deep });
  if (!paths) sc.world.path(".", sc.cwd, { deep });
  for (; i < ts.length; i++) {
    const t = ts[i];
    if (/^-(?:i?name|i?path|i?wholename|i?regex|i?lname|type|size|perm|user|group|mtime|mmin|atime|ctime|maxdepth|mindepth|printf|regextype)$/.test(t)) i++;
    else if (/^-(?:exec|execdir|ok|okdir)$/.test(t)) {
      const from = i + 1;
      while (i < ts.length && ts[i] !== ";" && ts[i] !== "+") i++;
      const inner = args.slice(from, i).map(w => ({ ...w, t: w.t.replace(/\{\}/g, ANY) }));
      if (inner.length) command(inner, { words: inner, redirs: [], pipe: c.pipe }, [], sc);
    } else if (/^-(?:delete|fprint\w*|fls)$/.test(t)) {
      if (sc.world.container) refuse(SERVICE("deleting or writing inside a running service"));
      if (t !== "-delete") place(ts[++i] || "", sc, { write: true });
    } else if (/^-(?:newer\w*|samefile|anewer|cnewer)$/.test(t)) place(ts[++i] || "", sc);
  }
}

// --- git: reading in any spelling, writing in none ------------------------------------

const LISTS: Record<string, RegExp> = {
  branch: /^(?:-[avrliq]+|-vv|--all|--list|--remotes|--show-current|--verbose|--(?:no-)?(?:color|column|abbrev)(?:=.*)?|--ignore-case|--omit-empty)$/,
  tag: /^(?:-l|--list|-n\d*|--(?:no-)?(?:color|column)(?:=.*)?|--ignore-case|--omit-empty)$/,
};
const LIST_VALUE = /^--(?:format|sort|contains|no-contains|merged|no-merged|points-at)(=.*)?$/;
const FETCH_OK = /^(?:-[aptnqvj46]+|--(?:all|prune|prune-tags|tags|no-tags|quiet|verbose|progress|dry-run|unshallow|atomic|ipv[46]|(?:depth|deepen|jobs|shallow-since)(?:=.*)?))$/;

function git(ts: string[], sc: Scope) {
  const no = () => refuse(GIT);
  let i = 0;
  const cwd = sc.cwd;
  for (; i < ts.length && isOpt(ts[i]); i++) {
    const t = ts[i];
    if (t === "-C") { chdir(ts[++i] || ".", sc); continue; }
    if (t === "--git-dir" || t === "--work-tree") { place(ts[++i] || "", sc); continue; }
    if (/^--(?:git-dir|work-tree)=/.test(t)) { place(t.slice(t.indexOf("=") + 1), sc); continue; }
    if (t === "-c") {
      if (!/^(?:color\.[\w.]+|core\.(?:quotepath|abbrev)|safe\.directory|log\.\w+|diff\.(?:renames|algorithm|context|noprefix|mnemonicprefix)|advice\.\w+|core\.pager=(?:cat|less)?$|pager\.\w+=(?:false|cat)$)/i.test(ts[++i] || "")) no();
      continue;
    }
    if (!/^(?:-p|-P|--(?:no-)?pager|--paginate|--no-optional-locks|--literal-pathspecs|--no-replace-objects|--bare|--version|--help|--html-path|--exec-path|-h)$/.test(t)) no();
  }
  const verb = ts[i], rest = ts.slice(i + 1), plain = rest.filter(t => !isOpt(t));
  try {
    if (!verb) return;
    if (verb.startsWith(ANY) || !RULE("git_read").includes(verb)) no();
    if (verb === "branch" || verb === "tag") {
      let listing = verb === "tag" ? false : !rest.length, values = false;
      for (let k = 0; k < rest.length; k++) {
        const t = rest[k], m = LIST_VALUE.exec(t);
        if (m) { listing = values = true; if (!m[1] && k + 1 < rest.length && !isOpt(rest[k + 1])) k++; }
        else if (LISTS[verb].test(t)) { if (/^--list$|^-[a-z]*l[a-z]*$/.test(t)) listing = values = true; }
        else if (isOpt(t) || !(listing && values)) no();
      }
      return;
    }
    if (verb === "fetch") {
      for (let k = 0; k < rest.length; k++) {
        if (/^--(?:depth|deepen|jobs|shallow-since)$|^-j$/.test(rest[k])) { k++; continue; }
        if (isOpt(rest[k]) ? !FETCH_OK.test(rest[k]) : !/^[\w./-]+$/.test(rest[k].replace(/^https:\/\//, ""))) no();
      }
      return;
    }
    const sub: Record<string, RegExp> = {
      remote: /^(?:|show|get-url)$/, stash: /^(?:list|show)$/, worktree: /^list$/, submodule: /^(?:|status|summary)$/,
      notes: /^(?:|list|show)$/, reflog: /^(?!expire|delete|drop|write)/, bundle: /^(?:verify|list-heads)$/, lfs: /^(?:ls-files|status|env|version)$/,
    };
    if (sub[verb] && !sub[verb].test(plain[0] || "")) no();
    if (verb === "symbolic-ref" && (plain.length > 1 || rest.some(t => /^(?:-d|--delete)$/.test(t)))) no();
    if (verb === "config" && !(rest.some(t => /^--(?:get|get-all|get-regexp|list|get-urlmatch)$|^-l$/.test(t)) || ["get", "list"].includes(plain[0]) ||
        (plain.length === 1 && !["set", "unset", "edit"].includes(plain[0]) && !rest.some(t => /^-e$|^--(?:edit|unset|add|replace|rename|remove)/.test(t))))) no();
    if (verb === "apply" && rest.some(t => /^--(?:index|cached|3way|unsafe-paths|directory)|^-3$/.test(t))) no();
    if (rest.some(t => /^--(?:ext-diff|upload-pack|receive-pack|exec|open-files-in-pager)|^-O/.test(t))) no();
    for (let k = 0; k < rest.length; k++) {
      const t = rest[k];
      if (/^-[SG]$|^--(?:grep|author|committer|format|pretty|date|since|until|after|before|word-diff-regex)$/.test(t) || (verb === "grep" && t === "-e")) { k++; continue; }
      if (/^-[SGL]|^--(?:grep|author|committer|format|pretty|date|word-diff-regex)=/.test(t)) continue;
      if (verb === "grep" && !isOpt(t) && !rest.slice(0, k).some(x => !isOpt(x)) && !rest.includes("-e")) continue;
      if (RULE("hidden").some(h => t.includes(basename(h))) && hidden(resolve(sc.cwd, t.replace(/^[^:]*:/, "").replace(/^\/+/, "")))) refuse(HIDDEN);
      if (/\s/.test(t)) continue;                                   // a message, a date
      argument(t, sc, { write: /^--output(?:=|$)/.test(t) });
    }
  } finally { sc.cwd = cwd; }
}

// --- docker, services, processes --------------------------------------------------------

const CONTAINER_OK = new Set(("ls cat head tail sed grep egrep fgrep zgrep rg find stat wc which type printenv env test [ [[ echo printf id " +
  "whoami date ps uname df du sort uniq cut tr awk gawk jq curl wget nginx readlink realpath basename dirname file md5sum sha256sum strings " +
  "true false : cd pwd export set for case read exit return break continue sleep tree hostname uptime pip pip3 dpkg apk nvidia-smi column nl tac less more diff cmp").split(" "));

function otherMembers(name: string) {
  const who = /(?:^|[-_@])(user\d+)(?=$|[-_])/.exec(name)?.[1];
  if (who && who !== CONFIG?.member) refuse(`refused: ${show(name)} belongs to somebody else in the house.`);
}

function dockerCmd(args: Word[], c: Cmd, before: Cmd[], sc: Scope) {
  if (sc.world.container) refuse(SERVICE("docker inside a container"));
  const ts = args.map(w => w.t);
  if (ts.some(t => t === "--help") || !ts.length) return;
  const { opts, rest } = options(args, ["-H", "--host", "--context", "-c", "--config", "-l", "--log-level"]);
  if (opts.some(([o]) => /^(?:-H|--host|--context|-c)$/.test(o))) refuse(UNCLEAR("it talks to another docker"));
  if (!rest.length) return;
  let verb = rest[0].t, a = rest.slice(1);
  const no = (what = verb) => refuse(SERVICE(`\`docker ${show(what)}\``));
  if (verb === "container" || verb === "image" || verb === "buildx" || verb === "builder") {
    if (!a.length) return;
    if (verb === "image" && ["ls", "list"].includes(a[0].t)) return;
    if (verb === "buildx" && !["build", "ls", "inspect", "version"].includes(a[0].t)) no();
    verb = a[0].t; a = a.slice(1);
  }
  const at = a.map(w => w.t);
  if (["volume", "network", "system", "context"].includes(verb)) {
    if (at[0] && !["ls", "list", "inspect", "df", "info", "show"].includes(at[0])) no(`${verb} ${at[0]}`);
    return;
  }
  if (verb === "compose") {
    const o = options(a, ["-f", "--file", "-p", "--project-name", "--project-directory", "--profile", "--env-file", "--parallel", "--ansi", "--progress"]);
    for (const [k, v] of o.opts) if (/^(?:-f|--file|--project-directory|--env-file)$/.test(k)) place(v, sc);
    const v = o.rest[0]?.t;
    if (v && !RULE("compose_read").includes(v)) no(`compose ${v}`);
    return;
  }
  if (verb === "exec") {
    const o = options(a, ["-e", "--env", "-u", "--user", "-w", "--workdir", "--env-file", "--detach-keys"]);
    const name = o.rest[0]?.t || "", inner = o.rest.slice(1);
    if (!name || VAGUE.test(name)) refuse(UNCLEAR("the container is a variable"));
    otherMembers(name);
    if (!inner.length) return;
    const { world, workdir } = containerWorld(name);
    const w = o.opts.find(([k]) => k === "-w" || k === "--workdir")?.[1];
    const inside: Scope = { world, cwd: w || workdir, vars: new Map(), wrote: new Map(), flows: sc.flows, depth: sc.depth + 1 };
    if (w) world.path(w, "/", {});
    return judge({ words: inner, redirs: c.redirs.filter(r => r.op.startsWith("<<")), pipe: c.pipe }, before, inside);
  }
  if (verb === "run" || verb === "create") {
    const flags = /^(?:-[ditP]+|--(?:rm|init|read-only|interactive|tty|detach|publish-all|quiet|no-healthcheck|privileged|oom-kill-disable|sig-proxy))$/;
    let i = 0;
    for (; i < at.length && isOpt(at[i]); i++) {
      let [k, v] = at[i].startsWith("--") && at[i].includes("=") ? [at[i].slice(0, at[i].indexOf("=")), at[i].slice(at[i].indexOf("=") + 1)] : [at[i], ""];
      if (k === "--privileged") no("run --privileged");
      if (flags.test(k)) continue;
      const joined = /^-([vpew])(.+)$/.exec(k);
      if (joined) { k = "-" + joined[1]; v = joined[2]; } else if (!v) v = at[++i] ?? "";
      if (/^--(?:pid|ipc|cap-add|security-opt|volumes-from|cgroupns|userns|restart|device-cgroup-rule)$/.test(k)) no(`run ${k}`);
      if (k === "-v" || k === "--volume") {
        const src = v.split(":")[0];
        if (!v.includes(":")) continue;                             // a volume of its own
        if (!/^[/~.]/.test(src) && !src.startsWith(sc.cwd)) refuse(UNCLEAR("a named volume may be a service's data"));
        sc.world.path(src, sc.cwd, {});
      } else if (k === "--mount") {
        if (!/type=(?:bind|tmpfs)/.test(v)) refuse(UNCLEAR("a named volume may be a service's data"));
        const src = /(?:src|source)=([^,]+)/.exec(v)?.[1];
        if (src) sc.world.path(src, sc.cwd, {});
      } else if (k === "--env-file" || k === "--device" || k === "--cidfile") place(v.split(":")[0], sc);
      else if (k === "-e" || k === "--env") { if (ENV_SECRET.test(v) && !v.includes("=")) refuse(SECRET); }
    }
    if ((at[i] || "").startsWith(ANY)) refuse(UNCLEAR("the image is a variable"));
    return;                                                         // what runs in it sees only what was mounted
  }
  if (verb === "cp") {
    const o = options(a, []).rest.map(w => w.t);
    if (/^[^/.~][^/:]*:/.test(o[1] || "")) no("cp into a container");
    const m = /^([^/:]+):(.*)$/.exec(o[0] || "");
    if (m) { otherMembers(m[1]); containerWorld(m[1]).world.path(m[2], "/", { deep: true }); }
    if (o[1] && o[1] !== "-") place(o[1], sc, { write: true });
    return;
  }
  if (verb === "build") {
    const used = () => { try { return docker("ps", "-a", "--format", "{{.Image}}").split("\n"); } catch { return refuse(UNCLEAR("docker did not say which images are in use")); } };
    for (let i = 0; i < at.length; i++) {
      const tag = at[i] === "-t" || at[i] === "--tag" ? at[++i] : /^(?:--tag=|-t)(.+)/.exec(at[i])?.[1];
      if (tag) { if (VAGUE.test(tag) || used().some(u => u.replace(/:latest$/, "") === tag.replace(/:latest$/, ""))) no(`build -t ${tag}`); }
      else argument(at[i], sc);
    }
    return;
  }
  if (verb === "inspect") {
    // The whole answer carries every credential the container was started with.
    const f = /^(?:-f|--format)$/, k = at.findIndex(t => f.test(t));
    const format = k >= 0 ? at[k + 1] || "" : /^(?:--format=|-f)(.+)/.exec(at.find(t => /^(?:--format=|-f.)/.test(t)) || "")?.[1] || "";
    const fields = [...format.matchAll(/(?:^|[\s({])(\.[\w.]*)/g)].map(m => m[1]);
    const ok = /^\.(?:State|Name|Id|Image|Created|RestartCount|Mounts|NetworkSettings|Source|Destination|Mode|RW|Type|IPAddress|Status|Health|Log|Output|HostConfig\.(?:RestartPolicy|PortBindings|Memory|NetworkMode|Runtime)|Config\.(?:Image|WorkingDir|User|ExposedPorts|Labels|Cmd|Entrypoint)|RepoTags|Size|Os|Architecture)\b/;
    if (!format || !fields.length || !fields.every(x => ok.test(x) || (x === "." && /range/.test(format)))) refuse("refused: `docker inspect` prints the service's credentials. Ask for fields: -f '{{.State.Status}}', '{{json .Mounts}}'.");
    return;
  }
  if (!RULE("docker_read").includes(verb)) no();
  for (const t of at) if (!isOpt(t)) otherMembers(t);
}

function homeStack(n: string, ts: string[]) {
  const verb = ts.find(t => !isOpt(t)) || "", only = ts.filter(isOpt);
  if (n === "deploy.py") {
    if (!ts.length || !ts.every(t => ["--check-contract", "--help", "-h", "--list", "--plan"].includes(t))) refuse(SERVICE("`deploy.py`"));
    return;
  }
  if (!RULE("home_stack_read").includes(verb) || only.some(t => /^--(?:apply|install|yes)/.test(t))) refuse(SERVICE(`\`home-stack ${show(verb)}\``.trim()));
}

// A process may be stopped when this conversation started it: same service
// cgroup, not one of the programs that hold this conversation up.
function ours(pid: number): boolean {
  try {
    const group = (p: number | string) => readFileSync(`/proc/${p}/cgroup`, "utf8");
    if (pid <= 1 || group(pid) !== group("self")) return false;
    for (let p = process.pid; p > 1;) {
      if (p === pid) return false;
      p = Number(/\)\s+\S\s+(\d+)/.exec(readFileSync(`/proc/${p}/stat`, "utf8"))?.[1] || 0);
    }
    return readlinkSync(`/proc/${pid}/exe`) !== readlinkSync("/proc/self/exe") ||
      !/omp|--mode\0rpc/.test(readFileSync(`/proc/${pid}/cmdline`, "utf8"));
  } catch (e: any) { return e?.code === "ENOENT" || e?.code === "ESRCH"; }   // gone already
}

function kill(n: string, ts: string[], sc: Scope) {
  if (sc.world.container) refuse(SERVICE("stopping a process inside a running service"));
  if (ts.some(t => t === "-l" || t === "-L" || t === "--list" || t === "-0") || /^-s\0?0$/.test(ts.join(""))) return;
  const nope = (what: string) => refuse(`refused: ${what} is not a process this conversation started. ` +
    "Find the pid with pgrep and stop your own by number.");
  if (n === "kill") {
    for (let i = 0; i < ts.length; i++) {
      const t = ts[i];
      if (t === "-s" || t === "-n") { i++; continue; }
      if (i === 0 && /^-(?:[A-Z][A-Z0-9]*|\d+)$/.test(t) && ts.length > 1) continue;
      if (t === "--" || t === JOB || /^%\w*$/.test(t)) continue;
      if (!/^-?\d+$/.test(t) || !ours(Math.abs(Number(t)))) nope(show(t));
    }
    return;
  }
  const args: string[] = n === "killall" ? ["-x"] : [];
  for (let i = 0; i < ts.length; i++) {
    if (/^-(?:\d+|[A-Z][A-Z0-9]+)$/.test(ts[i]) || /^--signal=/.test(ts[i])) continue;
    if (ts[i] === "--signal" || (n === "killall" && ts[i] === "-s")) { i++; continue; }
    if (n === "killall" && isOpt(ts[i])) continue;
    if (VAGUE.test(ts[i]) && ts[i].includes(ANY)) refuse(UNCLEAR("which processes to stop is a variable"));
    args.push(ts[i]);
  }
  let pids = "";
  try { pids = execFileSync("pgrep", args, { encoding: "utf8", timeout: 5000, stdio: ["ignore", "pipe", "ignore"] }); }
  catch (e: any) { if (e?.status !== 1) nope(`${n} ${ts.join(" ")}`); }
  for (const p of pids.split("\n").filter(Boolean)) if (!ours(Number(p))) nope(`pid ${p}, which that matches,`);
}

function containerFetch(ts: string[], sc: Scope) {
  for (let i = 0; i < ts.length; i++) {
    if (/^(?:-d|--data\S*|-F|--form\S*|-T|--upload-file|--json|--post-\S+)/.test(ts[i]) ||
        (/^(?:-X|--request)/.test(ts[i]) && !/^(?:GET|HEAD)$/i.test(ts[i].replace(/^(?:-X|--request=?)/, "") || ts[i + 1] || "")))
      refuse(SERVICE("sending something from inside a running service"));
    if (/^(?:-o|-O|--output)$/.test(ts[i])) place(ts[i + 1] || "", sc, { write: true });
  }
}

// --- omp ----------------------------------------------------------------------------------

// Every path a file tool names. `edit` has no path argument: each of its
// formats names the file in its text (`@@:open path`, `[path#hash]`,
// `*** Update File: path`), and one that names none is not let through.
const EDIT_FILE = [/^@@:open[ \t]+(.+?)[ \t]*$/gm, /^\[([^\]#\n]+)#/gm, /^\*\*\* (?:Add|Update|Delete) File:[ \t]*(.+?)[ \t]*$/gm,
  /^\*\*\* Move to:[ \t]*(.+?)[ \t]*$/gm, /^MV[ \t]+(.+?)[ \t]*$/gm];
const SCHEMES = /^(?:https?|local|artifact|agent|proc|omp|help|history|mcp):\/\//;

function toolPaths(tool: string, input: any): string[] {
  const out: string[] = [];
  for (const k of ["path", "file", "filePath", "file_path", "cwd", "workdir", "dir", "directory", "new_path", "rename", "new_name"])
    if (typeof input?.[k] === "string" && input[k]) out.push(input[k]);
  if (Array.isArray(input?.paths)) for (const p of input.paths) if (typeof p === "string") out.push(p);
  if (Array.isArray(input?.edits)) for (const e of input.edits) if (typeof e?.rename === "string") out.push(e.rename);
  if (typeof input?.input === "string" && (tool === "edit" || tool === "apply_patch")) {
    const before = out.length;
    for (const re of EDIT_FILE) for (const m of input.input.matchAll(re)) out.push(m[1].replace(/^"(.*)"$/, "$1"));
    if (out.length === before) refuse(UNCLEAR("the edit does not say which file"));
  }
  return out;
}

function filePath(p: string, cwd: string) {
  if (/^file:\/\//.test(p)) p = p.slice(7);
  if (SCHEMES.test(p)) return;
  if (/^[a-zA-Z][\w+.-]*:\/\//.test(p)) refuse(OUTSIDE(p));
  host.path(p, cwd, {});
  // `grep` and `read` take a list in one string, and a selector after a colon.
  for (const one of p.split(/[;,\s]+|:(?=[\w-])/)) if (one !== p && /^[/~]|(?:^|\/)\.\.(?:\/|$)/.test(one)) host.path(one, cwd, {});
  if (hidden(p.replace(/:[\w,.+-]*$/, ""))) refuse(HIDDEN);
}

export default function (pi: any) {
  pi.on("tool_call", async (event: any, ctx: any) => {
    const cwd: string = ctx?.cwd || process.cwd();
    const input = event?.input || {};
    try {
      // A raw request can ask a language server to run a command.
      if (event?.toolName === "lsp" && input.action === "request") refuse(UNCLEAR("a raw language-server request runs unseen"));
      for (const p of toolPaths(event?.toolName, input)) filePath(p, cwd);
      if (event?.toolName === "bash") {
        if (!CONFIG) refuse("refused: the house's rules could not be read, so nothing runs.");
        const env = input.env && typeof input.env === "object" ? Object.entries(input.env) : [];
        const sc: Scope = { world: host, cwd: input.cwd ? resolve(cwd, input.cwd) : cwd, vars: new Map(), wrote: new Map(), flows: false, depth: 0 };
        for (const [k, v] of env) assign(`${k}=${v}`, sc);
        run(String(input.command ?? ""), sc);
      }
    } catch (e: any) {
      // A bug here is a refusal too: the fence fails closed.
      return { block: true, reason: e instanceof Refused ? e.message : UNCLEAR(`the guard could not read it (${e?.message || e})`) };
    }
    return undefined;
  });
}
