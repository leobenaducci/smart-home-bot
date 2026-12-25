"""What every turn cost, and what kind of turn it was.

Run: python local/test_usage_stats.py   (needs Flask; skips loudly without it)

Nothing recorded token usage anywhere. Choosing a model was therefore done by
sending synthetic prompts to candidates and reasoning about the answers — a
proxy for the house's traffic, not the traffic. The one number that actually
decided it on 2026-08-16 (98% of input arrives cached, so cache_read dominates
and the headline input price misleads by 5x) came from a single log line
somebody happened to paste into a config comment.

Two things are worth pinning here.

**The taxonomy.** The breakdown the family wants — notificaciones, tareas,
las profesiones, Alfred normal — is already encoded in nanobot's
session key, so `_usage_scope` is the whole feature. Get it wrong and the page
is confidently mislabelled, which is worse than empty: somebody would move a
model on it.

**The cost model.** Uncached input is charged at `input` and the rest at
`cache_read`, and those differ by ~30x on the same model. Bill the cached
tokens at the input rate and every conclusion this page exists to support
inverts.
"""
import os
import shutil
import sys
import tempfile
import time

SRC = os.path.dirname(os.path.abspath(__file__))

try:
    import flask  # noqa: F401
except ImportError:
    print("SKIP: Flask is not installed here — run this where app.py can import.")
    raise SystemExit(0)

tmp = tempfile.mkdtemp(prefix="homecore-usage-")
dst = os.path.join(tmp, "local")
shutil.copytree(SRC, dst, ignore=shutil.ignore_patterns(
    "__pycache__", "backup_data", "history", "certs"))
os.makedirs(os.path.join(dst, "backup_data"), exist_ok=True)
# The catalogue, as the deployer stages it: beside app.py.
if not os.path.isdir(os.path.join(dst, "i18n")):
    shutil.copytree(os.path.join(SRC, "..", "..", "..", "i18n"), os.path.join(dst, "i18n"))
os.chdir(dst)
os.environ.update(SECRET_KEY="t" * 32, PROXY_SHARED_SECRET="p" * 32,
                  DEBUG_API_KEY="d" * 32,
                  # Who lives here and who is a parent. Both were literals in
                  # app.py -- `ADVANCED_USERS = {...}` -- and are supplied by
                  # the deployer now, so a suite that does not say leaves the
                  # house with no adults in it and every admin route answers
                  # 403 with "Solo administradores".
                  HOMECORE_MEMBERS="user1,user2,user4",
                  SPEND_SOFT_USD="5", SPEND_HARD_USD="15",
                  HOMECORE_ADMIN_MEMBERS="user1,user2")

USER1 = "user1"        # ADVANCED_USERS
USER2 = "user2"       # ADVANCED_USERS
USER4 = "user4"       # not an admin
with open(os.path.join(dst, "users.json"), "w", encoding="utf-8") as f:
    f.write('[{"username": "%s", "nanobot_id": 2}, {"username": "%s", "nanobot_id": 3},'
            ' {"username": "%s", "nanobot_id": 4}]' % (USER1, USER2, USER4))

sys.path.insert(0, dst)
import app as A  # noqa: E402

A.init_usage_db()
A.app.config['TESTING'] = True
client = A.app.test_client()

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


def _h(u=USER1):
    return {'X-Proxy-Secret': 'p' * 32, 'X-Proxy-User': u}


def send(session_key, model='deepseek-v4-flash', prompt=45571, cached=44544,
         completion=300, reasoning=0, tools=0, user=USER1, tool_names=None, route=None):
    body = {
        'session_key': session_key, 'model': model, 'tools': tools,
        'tool_names': tool_names or [],
        'usage': {'prompt_tokens': prompt, 'cached_tokens': cached,
                  'completion_tokens': completion,
                  'completion_tokens_details': {'reasoning_tokens': reasoning}},
    }
    if route:
        body['route'] = route
    return client.post('/chat/usage', headers=_h(user), json=body).get_json()


def summary(days=30, user=USER1):
    return client.get(f'/stats/api/summary?days={days}', headers=_h(user))


# --- The taxonomy -------------------------------------------------------------
print("\nwhat kind of turn was this")
DAY = '2026-08-16'
cases = [
    (f'websocket:homeweb:{USER1}:{DAY}:ev-notif', 'ev-notif', 'Notifications'),
    (f'websocket:homeweb:{USER1}:{DAY}:ev-geo', 'ev-geo', 'Location'),
    (f'websocket:homeweb:{USER1}:{DAY}:ev-task', 'ev-task', 'Chores'),
    (f'websocket:homeweb:{USER1}:{DAY}:ev-ask-{USER2}', 'ev-ask', 'Household questions'),
    (f'websocket:homeweb:{USER1}:{DAY}:dev', 'dev', 'Programmer'),
    (f'websocket:homeweb:{USER1}:{DAY}:dev', 'dev', 'Programmer'),
    (f'websocket:homeweb:{USER1}:{DAY}:edu', 'edu', 'Teacher'),
    (f'websocket:homeweb:{USER1}:{DAY}:dsg', 'dsg', 'Designer'),
    (f'websocket:homeweb:{USER1}:{DAY}:dlg-dsg', 'dlg', 'Delegations between professions'),
    # The heartbeat reports a bare scope: it is not a conversation and has no
    # homeweb key. Its own row, because an unrecognised key falls through to
    # `sub` and a missing one reads as ordinary chat -- and this turn was
    # invisible on the page for long enough already.
    ('ev-heartbeat', 'ev-heartbeat', 'Heartbeat'),
    ('whatsapp:56911111111', 'whatsapp', 'WhatsApp'),
    # A conversation start in milliseconds — an ordinary chat.
    (f'websocket:homeweb:{USER1}:{DAY}:1786897021264', '', 'Ordinary Alfred'),
    # The plain day session, no conversation segment at all.
    (f'websocket:homeweb:{USER1}:{DAY}', '', 'Ordinary Alfred'),
]
for key, scope, label in cases:
    got = A._usage_scope(key)
    check(f"{label:32} <- {key.split(':')[-1][:22]}", got == scope, f"got {got!r}")
    check(f"   and it is named '{label}'", A._usage_label(got)[0] == label,
          A._usage_label(got))

check("a subagent is not miscounted as ordinary chat",
      A._usage_scope('subagent:research-1786897021') == 'sub')
check("and an empty key does not crash", A._usage_scope(None) == '')

# The professions are read from CHAT_SPACES, not a second copy.
check("every profession scope resolves to its own name",
      all(A._usage_label(s)[0] == A.CHAT_SPACES[sp]['title']
          for s, sp in A.CHAT_SCOPE_SPACES.items()),
      {s: A._usage_label(s)[0] for s in A.CHAT_SCOPE_SPACES})


# --- The cost model -----------------------------------------------------------
print("\nwhat a turn costs")
# The house's own measured ordinary turn, on the incumbent model.
# Re-based on Zen's prices, 2026-09-01. The numbers moved because the provider
# did: `deepseek-v4-flash` was 0.22/0.66/0.007 on the flat Go plan and is
# 0.14/0.28/0.028 on Zen -- cheaper input, four times the cache read -- which
# is why an ordinary turn costs *more* here despite the cheaper headline.
c = A._usage_cost('deepseek-v4-flash', 45571, 44544, 300)
check("an ordinary flash turn is ~0.00148", abs(c - 0.001475) < 5e-6, c)
check("cached tokens are NOT billed at the input rate",
      c < A._usage_cost('deepseek-v4-flash', 45571, 0, 300) / 3,
      (c, A._usage_cost('deepseek-v4-flash', 45571, 0, 300)))
check("gpt-5-nano is about a quarter of flash",
      0.24 < A._usage_cost('gpt-5-nano', 45571, 44544, 300) / c < 0.30,
      A._usage_cost('gpt-5-nano', 45571, 44544, 300) / c)
check("luna is a wash against flash",
      0.95 < A._usage_cost('gpt-5.6-luna', 45571, 44544, 300) / c < 1.02)
# The whole reason this table carries three numbers and not one. gpt-oss-20b
# is a third of flash's input price and publishes no cached rate at all, so an
# ordinary turn -- which is mostly re-sent history -- costs half again as much.
# This is not hypothetical: it is why `notifications` came off that model.
check("gpt-oss-20b costs MORE than flash despite a cheaper input price — cache_read",
      A._usage_cost('openai/gpt-oss-20b', 45571, 44544, 300) > c * 1.5
      and A.USAGE_RATES['openai/gpt-oss-20b'][0]
          < A.USAGE_RATES['deepseek-v4-flash'][0])
check("an unknown model has no invented price", A._usage_cost('some-new-model', 100, 0, 10) is None)


# --- Ingest and roll-up --------------------------------------------------------
print("\nthe page's numbers")
for key, _, _ in cases:
    send(key)
send(f'websocket:homeweb:{USER2}:{DAY}:ev-notif', user=USER2, completion=100)
send(f'websocket:homeweb:{USER1}:{DAY}:1786897021264', model='gpt-5.6-luna',
     completion=40, tools=3)
send(f'websocket:homeweb:{USER1}:{DAY}:1786897021264', model='some-new-model')

r = summary()
check("the summary loads", r.status_code == 200, r.status_code)
d = r.get_json()
check("every record is counted", d['total']['turns'] == len(cases) + 3, d['total']['turns'])
check("tools are summed", d['total']['tools'] == 3, d['total']['tools'])
check("an unpriced model is flagged, not silently zero",
      d['total']['unpriced'] == 1, d['total']['unpriced'])
check("it still counts that turn's tokens",
      d['total']['prompt'] == 45571 * (len(cases) + 3), d['total']['prompt'])

scopes = {s['key']: s for s in d['by_scope']}
check("ordinary chat is its own line", scopes['']['turns'] == 4, scopes.get(''))
check("notifications from two people land together",
      scopes['ev-notif']['turns'] == 2, scopes.get('ev-notif'))
check("the scope rows carry their labels",
      scopes['dev']['label'] == 'Programmer' and scopes['whatsapp']['icon'] == '💬')

models = {m['key']: m for m in d['by_model']}
check("models are split out", 'gpt-5.6-luna' in models and 'deepseek-v4-flash' in models,
      list(models))
check("the unknown model appears with zero cost",
      models['some-new-model']['cost'] == 0 and models['some-new-model']['turns'] == 1)

users = {u['key']: u for u in d['by_user']}
check("per person, and named", users[USER2]['label'] and users[USER2]['turns'] == 1,
      users.get(USER2))
check("the split adds up to the total cost",
      abs(sum(d['split'].values()) - d['total']['cost']) < 1e-6,
      (sum(d['split'].values()), d['total']['cost']))
check("cached input is the biggest slice of the bill",
      d['split']['cached_in'] > d['split']['uncached_in'], d['split'])
# No budget set is the default, and the page has to tell that apart from a
# budget of zero: `cap` and `pct` are None, not 0, so the bar is not drawn
# rather than drawn full. These used to assert $60 and $12 -- the flat
# OpenCode Go plan's ceilings, which stopped describing anything when the
# stack moved to per-token billing.
check("with no budget set there is no ceiling to report",
      d['caps']['month']['cap'] is None and d['caps']['h5']['cap'] is None,
      d['caps'])
check("and no percentage either, which is not the same as zero",
      d['caps']['month']['pct'] is None, d['caps']['month'])
check("the spend itself is still reported",
      d['caps']['month']['spent'] > 0, d['caps']['month'])

# And with one set, it is measured against it.
_prev = (A.USAGE_CAP_MONTH, A.USAGE_CAP_5H)
A.USAGE_CAP_MONTH, A.USAGE_CAP_5H = 60.0, 12.0
try:
    _b = summary().get_json()['caps']
    check("a budget that is set is drawn against",
          _b['month']['cap'] == 60.0 and _b['h5']['cap'] == 12.0, _b)
    check("and the house is nowhere near it", _b['month']['pct'] < 1, _b['month'])
finally:
    A.USAGE_CAP_MONTH, A.USAGE_CAP_5H = _prev
check("there is a day series to draw", len(d['by_day']) == 1, d['by_day'])


# --- Who may look -------------------------------------------------------------
print("\nwhose numbers these are")
check("an admin may", summary(user=USER1).status_code == 200)
check("the other admin may", summary(user=USER2).status_code == 200)
check("a child may not — this is the whole house's traffic",
      summary(user=USER4).status_code == 403)
with client.session_transaction() as s:
    s['user'] = USER4
check("and the page redirects rather than rendering",
      client.get('/stats').status_code in (301, 302))
with client.session_transaction() as s:
    s['user'] = USER1
check("while an admin gets the page", client.get('/stats').status_code == 200)


# --- Degrading -----------------------------------------------------------------
print("\nwhen the report is odd")
check("a report with no usage is accepted and ignored",
      client.post('/chat/usage', headers=_h(), json={'session_key': 'x'}).status_code == 200)
before = summary().get_json()['total']['turns']
send('websocket:homeweb:%s:%s:ev-notif' % (USER1, DAY), prompt=0, cached=0, completion=0)
check("a zero-token turn still counts as a turn",
      summary().get_json()['total']['turns'] == before + 1)
# deepseek reports the cached count under a name of its own.
client.post('/chat/usage', headers=_h(), json={
    'session_key': f'websocket:homeweb:{USER1}:{DAY}:ev-geo', 'model': 'deepseek-v4-flash',
    'usage': {'prompt_tokens': 1000, 'prompt_cache_hit_tokens': 900, 'completion_tokens': 10}})
check("deepseek's prompt_cache_hit_tokens is read as cached",
      summary().get_json()['total']['cached'] >= 900)
# and the OpenAI-shaped ones nest it.
client.post('/chat/usage', headers=_h(), json={
    'session_key': f'websocket:homeweb:{USER1}:{DAY}:ev-geo', 'model': 'gpt-5.6-luna',
    'usage': {'prompt_tokens': 1000, 'prompt_tokens_details': {'cached_tokens': 800},
              'completion_tokens': 10}})
check("so is the nested prompt_tokens_details.cached_tokens",
      summary().get_json()['total']['cached'] >= 1700)

# And the Anthropic shape, which was missing. A name this list does not know
# does not read as a gap in the reader -- it reads as a model that does not
# cache, and eleven Designer turns at 300-900k prompt tokens each were counted
# that way before anybody looked.
client.post('/chat/usage', headers=_h(), json={
    'session_key': f'websocket:homeweb:{USER1}:{DAY}:dsg', 'model': 'gpt-6-astra',
    'usage': {'prompt_tokens': 1000, 'cache_read_input_tokens': 700,
              'completion_tokens': 10}})
check("and Anthropic's cache_read_input_tokens is read as cached",
      summary().get_json()['total']['cached'] >= 2400)

# --- Routing --------------------------------------------------------------------
# Which tier a turn ran on and who decided (docs/routing.md). An escalation is
# two records -- the cheap attempt that failed and the strong continuation --
# and only the continuation says `escalation`, so it is counted once.
print("\nrouting: the tier, the label, and escalations per label")
chat_key = f'websocket:homeweb:{USER1}:{DAY}:1700000000000'
send(chat_key, model='deepseek-v4-flash', prompt=30000, cached=29000,
     route={'tier': 'everyday', 'label': 'action', 'source': 'model',
            'escalated': True, 'escalated_from': 'bad_invocation'})
send(chat_key, model='deepseek-v4-pro', prompt=30000, cached=0,
     route={'tier': 'powerful', 'label': 'action', 'source': 'escalation',
            'escalated': True, 'escalated_from': 'bad_invocation'})
send(chat_key, model='deepseek-v4-pro', prompt=30000, cached=0,
     route={'tier': 'powerful', 'label': 'complex', 'source': 'model'})
send(chat_key, model='deepseek-v4-flash', prompt=30000, cached=29000)   # a record with no route at all
by_route = {r['key']: r for r in summary().get_json()['by_route']}
check("the cheap attempt is filed under its tier and label",
      by_route.get('everyday/action', {}).get('turns') == 1, by_route.keys())
check("the continuation is filed under powerful, and is the one escalation",
      by_route.get('powerful/action', {}).get('turns') == 1
      and by_route['powerful/action'].get('escalations') == 1, by_route.get('powerful/action'))
check("a turn that started strong on the classifier's word is not an escalation",
      by_route.get('powerful/complex', {}).get('escalations') == 0, by_route.get('powerful/complex'))
check("a record with no route is in the totals and in no route",
      'everyday/-' not in by_route and '/-' not in ''.join(by_route), by_route.keys())
check("the money follows the tier",
      by_route['powerful/complex']['cost'] > by_route['everyday/action']['cost'])

# --- By provider ---------------------------------------------------------------
# A model name does not say who served it: deepseek-v4-flash runs on OpenCode
# Zen and on NanoGPT, and a rescued turn runs somewhere else again. nanobot
# says which, and rows from before it did are "not recorded", never guessed.
print("\nby provider: who served each turn")
for prov, model in (('nanogpt', 'deepseek/deepseek-v4.1-flash'), ('nanogpt', 'deepseek/deepseek-v4-pro'),
                    ('custom', 'deepseek-v4-flash'), ('ollama_text', 'qwen3.5:9b'),
                    (' Together_AI\n', 'Qwen/Qwen3.8-Flash')):
    client.post('/chat/usage', headers=_h(), json={
        'session_key': chat_key, 'model': model, 'provider': prov,
        'usage': {'prompt_tokens': 1000, 'completion_tokens': 100}})
by_provider = {r['key']: r for r in summary().get_json()['by_provider']}
check("two NanoGPT models are one provider row",
      by_provider.get('nanogpt', {}).get('turns') == 2, by_provider.keys())
check("the same model name on Zen is its own row", by_provider.get('custom', {}).get('turns') == 1)
check("labelled for a person", by_provider.get('nanogpt', {}).get('label') == 'NanoGPT'
      and by_provider.get('custom', {}).get('label') == 'OpenCode Zen', by_provider.get('custom'))
check("a local server says it is local",
      by_provider.get('ollama_text', {}).get('label') == 'Local Ollama (text)', by_provider.get('ollama_text'))
check("a provider name is cleaned to its key, not stored as sent",
      by_provider.get('together_ai', {}).get('label') == 'Together AI', by_provider.keys())
check("rows from before providers were recorded are said to be",
      by_provider.get('', {}).get('label', '').startswith('Not recorded'), by_provider.get(''))
check("every turn is in exactly one provider row",
      sum(r['turns'] for r in by_provider.values()) == summary().get_json()['total']['turns'])
page = client.get('/stats', headers=_h()).get_data(as_text=True)
check("and the page draws it", 'id="by-provider"' in page and 'd.by_provider' in page)

# --- Reachable from the phone ---------------------------------------------------
print("\nfinding it from the chat page")
html = open(os.path.join(dst, "templates", "chat.html"), encoding="utf-8").read()
debug = html[html.index('id="debug-group"'):]
debug = debug[:debug.index("</div>")]
check("it is in the Debug group, which is where somebody goes looking",
      "/stats" in debug, debug[:200])
check("as a link and not a panel — the page already exists",
      'href="/stats"' in debug)
check("and it opens in place, not a new tab (the app is a WebView)",
      "target=" not in debug.split('href="/stats"')[1][:120])
check("admin-only, matching the route that redirects everybody else",
      "{% if is_admin %}" in html[:html.index('href="/stats"')][-400:], "not gated")

with client.session_transaction() as s2:
    s2['user'] = USER1
page = client.get('/chat').get_data(as_text=True)
check("an admin sees the entry on the real page", 'href="/stats"' in page)
with client.session_transaction() as s2:
    s2['user'] = USER4
page = client.get('/chat').get_data(as_text=True)
check("a child does not", 'href="/stats"' not in page)

# --- What the turns actually did ----------------------------------------------
print("\nwhich tools were called")
before = summary().get_json()['total']['tools']
# The count alone was what this recorded at first: it answers "was that turn
# busy" and never "busy doing what", which is the question worth the storage.
send('websocket:homeweb:%s:2026-08-18:1787000000000' % USER1,
     tool_names=['exec', 'exec', 'read_file', 'web_search',
                 'mcp_brightdata_search_engine', 'skill:finanzas', 'skill:whatsapp'])
d = summary().get_json()
tools = {t['label']: t['calls'] for t in d.get('by_tool', [])}
check("every call is counted, repeats included", tools.get('Commands') == 2, tools)
# The point of the whole exercise: every skill runs through exec, so without
# this the row says «Comandos» and never which skill was doing the spending.
check("each skill is its own row", tools.get('Skill · finanzas') == 1
      and tools.get('Skill · whatsapp') == 1, tools)
check("and is not folded back into the commands row", tools.get('Commands') == 2, tools)
check("and the others too", tools.get('Reading files') == 1 and tools.get('Web search') == 1, tools)
check("an mcp tool is named by what it is", 'brightdata search engine' in tools, tools)
# Ranked by cost now, not by call count: the page exists to answer where the
# money goes, and a tool called constantly for free is not the answer.
by = {t['label']: t for t in d['by_tool']}
check("a tool used twice in one turn is one turn, two calls",
      by['Commands']['calls'] == 2 and by['Commands']['turns'] == 1, by)
check("and it carries the turn's prompt, not a share of it",
      by['Commands']['prompt'] == 45571, by['Commands'])
check("with the average spelled out",
      by['Commands']['avg_prompt'] == 45571, by['Commands'])
check("the cached part comes along", by['Commands']['cached'] == 44544, by)
check("and so does what the turn cost", by['Commands']['cost'] > 0, by)
# A label can fold several real tools, and the row says which rather than
# leaving the reader to guess what «Leer archivos» was.
check("a row names the real tools behind it", by['Commands']['names'] == ['exec'], by['Commands'])
check("and a skill row names itself",
      by['Skill · finanzas']['names'] == ['skill:finanzas'], by['Skill · finanzas'])
# Every tool in that turn is charged the whole turn — the only honest
# arithmetic available, since nothing says which tool the 45k prompt was for.
check("each tool in a turn carries the same turn cost",
      abs(by['Reading files']['cost'] - by['Commands']['cost']) < 1e-9, by)
# `tools` stays exactly what the caller sent. The names are extra, not a
# recount: rows written before names existed still have a truthful count, and a
# derived one would make those rows disagree with these.
check("the count is the caller's, not derived from the names",
      d['total']['tools'] == before, (before, d['total']['tools']))

# Rows written before this existed have no names, and must not break the fold
# or invent a tool called ''.
send('websocket:homeweb:%s:2026-08-18:1787000000001' % USER1, tools=3)
d = summary().get_json()
check("a row with no names adds nothing to the breakdown",
      sum(t['calls'] for t in d['by_tool']) == 7, d['by_tool'])
check("but still counts as calls in the total",
      d['total']['tools'] == before + 3, (before, d['total']['tools']))

# It arrives over HTTP and ends up rendered, so it is cleaned on the way in.
send('websocket:homeweb:%s:2026-08-18:1787000000002' % USER1,
     tool_names=['<script>alert(1)</script>', 'x' * 200, '', 'read_file'])
d = summary().get_json()
labels = ' '.join(t['label'] for t in d['by_tool'])
check("markup cannot survive the trip", '<' not in labels and '>' not in labels, labels)
check("nor can an unbounded name", max(len(t['label']) for t in d['by_tool']) <= 60, labels)
check("and an empty name is not a tool", '' not in [t['label'] for t in d['by_tool']])

print("\nand the overlap is stated rather than hidden")
page_src = open(os.path.join(SRC, "templates", "stats.html"), encoding="utf-8").read()
check("the note says why the shares exceed 100%",
      'more than 100%' in page_src, 'the reader would think it was a bug')
check("and that an even split was refused on purpose",
      'would be invented' in page_src)

print("\nand the page has somewhere to draw it")
page = client.get('/stats', headers=_h()).get_data(as_text=True)
check("the section exists", 'id="by-tool"' in page)
check("with its own renderer", 'toolTable(' in page)
for col in ('Calls', 'Turns', 'Mean prompt', 'Cached'):
    check(f"and a «{col}» column", col in page, col)

print("\nhow the turn went, kept past the assistant's restart")
import sqlite3  # noqa: E402
client.post('/chat/usage', headers=_h(), json={
    'session_key': 'websocket:homeweb:%s:2026-09-29:1790000000001' % USER1,
    'model': 'deepseek-v4.1-flash', 'usage': {'prompt_tokens': 900},
    'stop_reason': 'Empty_Final_Response; DROP TABLE',
    'route': {'tier': 'everyday', 'label': 'action', 'source': 'model',
              'classifier_ms': 412, 'escalated': True, 'escalated_from': 'max_iterations'},
    'turn': {'turn_id': 'ABCDEF0123456789', 'latency_ms': 8123, 'call_errors': 1,
             'tool_errors': 2, 'retry_wait_ms': 1500,
             'events': {'parse:dsml': 2, 'tool_error:exec': 1, '<b>x</b>': 1, 'bad': 'many'},
             'errors': ['model m: 400 invalid_request_error: Invalid `signature`\nin `thinking` block',
                        'tool read_file: File not found', 42, 'x' * 900, 'a fourth one']},
})
client.post('/chat/usage', headers=_h(), json={
    'session_key': 'x', 'model': 'm', 'usage': {'prompt_tokens': 1},
    'turn': {'turn_id': 'feed', 'events': {f'code{i}': 1 for i in range(60)}}})
db = sqlite3.connect(A.USAGE_DB_PATH)
r = db.execute('SELECT stop_reason, turn_id, latency_ms, call_errors, tool_errors, '
               'retry_wait_ms, classifier_ms, escalated, escalated_from FROM token_usage '
               "WHERE turn_id = 'abcdef0123456789'").fetchone()
check("the stop reason is kept, and only as a word", r[0] == 'empty_final_responsedroptable'[:32], r)
check("the turn id joins the rows", r[1] == 'abcdef0123456789', r)
check("latency and failures are columns", r[2:6] == (8123, 1, 2, 1500), r)
check("and so is the classifier's escalation", r[6:] == (412, 1, 'max_iterations'), r)
ev = dict(db.execute("SELECT code, n FROM turn_events WHERE turn_id = 'abcdef0123456789'"))
check("the runner's codes land in turn_events", ev.get('parse:dsml') == 2
      and ev.get('tool_error:exec') == 1, ev)
check("markup is stripped from a code", 'bxb' in ev and not any('<' in c for c in ev), ev)
check("a count that is not a number is dropped", 'bad' not in ev, ev)
capped = db.execute("SELECT COUNT(*) FROM turn_events WHERE turn_id = 'feed'").fetchone()[0]
check("and one row carries at most forty codes", capped == 40, capped)
errs = [t for (t,) in db.execute("SELECT text FROM turn_errors WHERE turn_id = 'abcdef0123456789' "
                                 "ORDER BY id")]
check("a failure's words are kept beside its codes",
      errs[0] == 'model m: 400 invalid_request_error: Invalid `signature` in `thinking` block', errs)
check("one per error, a non-string dropped, at most three looked at",
      errs[1] == 'tool read_file: File not found' and len(errs) == 2, errs)
client.post('/chat/usage', headers=_h(), json={
    'session_key': 'x', 'model': 'm', 'usage': {'prompt_tokens': 1},
    'turn': {'turn_id': 'feedface', 'errors': ['y' * 900]}})
long_ = db.execute("SELECT length(text) FROM turn_errors WHERE turn_id = 'feedface'").fetchone()
check("and none longer than the assistant could have sent", long_ == (300,), long_)
client.post('/chat/usage', headers=_h(), json={'session_key': 'ev-heartbeat', 'model': 'm',
                                               'usage': {'prompt_tokens': 5}})
r = db.execute('SELECT stop_reason, turn_id, latency_ms FROM token_usage '
               'ORDER BY id DESC LIMIT 1').fetchone()
check("a report with no turn leaves latency unknown, not zero", r == ('', '', None), r)
db.close()

# --- What is priced, and what is free ----------------------------------------
print("\nthe 2026-12 roles are priced, and the household's own card is free")
import sqlite3  # noqa: E402


def _stored(model, provider):
    client.post('/chat/usage', headers=_h(), json={
        'session_key': f'websocket:homeweb:{USER1}:{DAY}', 'model': model, 'provider': provider,
        'usage': {'prompt_tokens': 1_000_000, 'cached_tokens': 900_000, 'completion_tokens': 10_000}})
    con = sqlite3.connect(A.USAGE_DB_PATH)
    v = con.execute('SELECT cost_usd FROM token_usage WHERE model = ? ORDER BY id DESC LIMIT 1',
                    (model,)).fetchone()[0]
    con.close()
    return v


for m in ('claude-haiku-5-5', 'gpt-6-luna', 'claude-sonnet-5-5', 'gpt-6-sol'):
    check(f"{m} is priced (it was recorded unpriced for weeks)", (_stored(m, 'custom') or 0) > 0)
check("Haiku: 100k uncached x 0.10 + 900k cached x 0.01 + 10k out x 0.50",
      abs(_stored('claude-haiku-5-5', 'custom') - (0.01 + 0.009 + 0.005)) < 1e-9)
check("a turn on the house's own card costs nothing, which is not 'unknown'",
      _stored('gemma4:e4b', 'ollama_text') == 0.0)
check("nor does a model reached by its path on disk",
      _stored('/var/lib/home-stack/models/x.gguf', 'ollama_bolt') == 0.0)
check("NanoGPT is a flat subscription: nothing per turn", _stored('z-ai/glm-5.3', 'nanogpt') == 0.0)
check("an unknown paid model still says unknown", _stored('somebody/new-model', 'together') is None)

con = sqlite3.connect(A.USAGE_DB_PATH)
today = time.strftime('%Y-%m-%d')
con.executemany(
    "INSERT INTO token_usage (username, ts, day, scope, model, prompt_tokens, cached_tokens, "
    "completion_tokens, provider, cost_usd) VALUES (?,?,?,?,?,?,?,?,?,NULL)",
    [(USER1, 0, today, 'dsg', 'gpt-6-sol', 1_000_000, 0, 0, 'custom'),
     (USER1, 0, '2020-01-01', 'dsg', 'gpt-6-sol', 1_000_000, 0, 0, 'custom'),
     (USER1, 0, '2020-01-01', '', 'gemma4:e4b', 5, 0, 0, 'ollama_text'),
     (USER1, 0, today, '', 'z-ai/glm-5.3', 5, 0, 0, '')])
A._usage_backfill_unpriced(con)
rows = con.execute("SELECT day, model, provider, cost_usd FROM token_usage WHERE ts = 0 "
                   "ORDER BY id").fetchall()
con.close()
check("a recent turn recorded before its rate existed is priced now", rows[0][3] == 2.0, rows)
check("an old one is left alone: today's rate is not that day's", rows[1][3] is None, rows)
check("a free turn is free whenever it ran", rows[2][3] == 0.0, rows)
check("a row that does not say its provider stays unknown", rows[3][3] is None, rows)

# --- What one person may spend in a month --------------------------------------
print("\na monthly limit per person: a warning, a pause, an approval")
import hashlib  # noqa: E402
from unittest import mock  # noqa: E402
import json  # noqa: E402

pushed = []
A._notify_user = lambda who, msg, **kw: pushed.append(
    ('admins' if who in A.ADVANCED_USERS else 'user', who, msg, kw)) or True


def spend(user, dollars, provider='custom', model='claude-sonnet-5-5'):
    # Sonnet: $2 per million uncached prompt tokens.
    client.post('/chat/usage', headers=_h(user), json={
        'session_key': f'websocket:homeweb:{user}:{DAY}', 'model': model, 'provider': provider,
        'usage': {'prompt_tokens': int(dollars / 2 * 1_000_000), 'cached_tokens': 0,
                  'completion_tokens': 0}})


def budget(user):
    return client.get('/chat/budget', headers=_h(user)).get_json()


start = budget(USER4)['used']
check("a person under the limits may write", budget(USER4)['state'] == 'ok', budget(USER4))
spend(USER4, 5.2 - start)
b = budget(USER4)
check("past $5 they are warned, and may still write", b['state'] == 'warned' and 'message' not in b, b)
check("the person is told once", [p for p in pushed if p[0] == 'user' and p[1] == USER4].__len__() == 1, pushed)
ADMINS = len(A.ADVANCED_USERS)
check("and each admin once", [p for p in pushed if p[0] == 'admins'].__len__() == ADMINS, pushed)
check("the soft warning needs nothing from the admins: no button",
      all(not p[3].get('actions') for p in pushed), pushed)
spend(USER4, 1)
check("more spending does not repeat the warning", len(pushed) == 1 + ADMINS, pushed)
spend(USER4, 50, provider='opencode-go', model='opencode-go/kimi-k3')
check("the flat Go plan is not counted", budget(USER4)['used'] < 15, budget(USER4))
spend(USER4, 9)
b = budget(USER4)
check("past $15 their messages are paused", b['state'] == 'blocked', b)
check("with a message the assistant shows instead of answering",
      bool(b.get('message')), b)
hard = pushed[1 + ADMINS:]
check("the pause is told to the person and to each admin, once",
      [p[0] for p in hard] == ['user'] + ['admins'] * ADMINS, hard)
btn = [a for p in hard if p[0] == 'admins' for a in (p[3].get('actions') or [])]
check("the admins' push carries an Approve button for that person",
      len(btn) == ADMINS and all(b['url'].endswith('/stats/api/spend/approve-native')
                                 and json.loads(b['body']) == {'user': USER4} for b in btn), btn)
check("every push opens the chat", all(p[3].get('click') for p in pushed), pushed)
spend(USER4, 1)
check("and not again while it lasts", len(pushed) == 2 * (1 + ADMINS), pushed)

r = client.post('/stats/api/spend/approve', headers=_h(USER4), json={'user': USER4})
check("a person cannot approve themselves unless an admin", r.status_code == 403, r.status_code)
r = A.app.test_client().post('/stats/api/spend/approve-native', headers=_h(USER1),
                             json={'user': USER4})
b = budget(USER4)
check("an admin's approval lets them write again, from zero",
      r.status_code == 200 and b['state'] == 'ok' and b['used'] == 0, b)
check("and they are told", pushed[-1][0] == 'user' and pushed[-1][1] == USER4, pushed[-1])
n = len(pushed)
spend(USER4, 5.5)
check("another $5 warns again", budget(USER4)['state'] == 'warned' and len(pushed) == n + 1 + ADMINS,
      pushed[n:])
spend(USER4, 10)
check("and another $15 pauses again", budget(USER4)['state'] == 'blocked', budget(USER4))

house = {'X-Service-Token': hashlib.sha256(('p' * 32 + ':svc:nanobot-house').encode()).hexdigest()}
r = client.post('/chat/usage', headers=house, json={
    'session_key': 'voice:kitchen', 'model': 'claude-haiku-5-5', 'provider': 'custom',
    'usage': {'prompt_tokens': 1000, 'cached_tokens': 0, 'completion_tokens': 10}})
hb = client.get('/chat/budget', headers=house).get_json()
check("the house assistant reports its own spend, as 'house'",
      r.status_code == 200 and hb['user'] == 'house' and hb['spent'] > 0, hb)
check("a stranger's token is refused", A.app.test_client().get('/chat/budget', headers={
    'X-Service-Token': 'x'}).status_code == 401)
ov = client.get('/stats/api/spend', headers=_h(USER1)).get_json()
check("the admins see everybody's month, the house included",
      {p['user'] for p in ov['people']} >= {USER4, 'house'}, ov)
check("and nobody else does", client.get('/stats/api/spend', headers=_h(USER4)).status_code == 403)

# --- A model provider that stopped answering (2026-12-24) ----------------------
print("\na provider out of credit, or down: told once, and once when it is back")
member = {'X-Proxy-Secret': hashlib.sha256(f"{'p' * 32}:{USER4}".encode()).hexdigest(),
          'X-Proxy-User': USER4}
clock = [int(time.time())]
real_time, A.time.time = A.time.time, lambda: clock[0]


def report(provider, state, after=0, headers=member):
    """What the admins get pushed for this report, *after* seconds later."""
    clock[0] += after
    del pushed[:]
    r = A.app.test_client().post('/chat/provider-status', headers=headers,
                                 json={'provider': provider, 'state': state})
    assert r.status_code == 200, r.status_code
    return [p[3].get('title') for p in pushed]


first = report('anthropic', 'credit')
check("an empty account is told to each admin at once",
      len(first) == ADMINS and 'Anthropic' in first[0] and {p[0] for p in pushed} == {'admins'}, first)
check("  in words from the catalogue", 'outage.' not in str(pushed) and '{' not in pushed[0][2], pushed)
check("  not again from another assistant, nor on later failures",
      not report('anthropic', 'credit', headers=house) and not report('anthropic', 'credit', 900)
      and not report('anthropic', 'down', 60) and not report('anthropic', 'credit', 5 * 3600))
check("  an answer that began before it does not call it over", not report('anthropic', 'ok', 5))
check("one push when it is back", len(report('anthropic', 'ok', 600)) == ADMINS)
check("  and only one", not report('anthropic', 'ok', 60))
check("  an account that flaps is not told each time", not report('anthropic', 'credit', 60))
check("  but is, once it lasts", len(report('anthropic', 'credit', 1800)) == ADMINS)

check("a provider that fails for a moment is nobody's news",
      not report('custom', 'down') and not report('custom', 'down', 120)
      and not report('custom', 'ok', 30) and not report('custom', 'down', 300))
check("down for some minutes is, once", len(report('custom', 'down', 300)) == ADMINS
      and not report('custom', 'down', 300))
check("  and that it is the credit after all is news too",
      len(report('custom', 'credit', 60)) == ADMINS and not report('custom', 'down', 60))
check("two failures hours apart are not an outage",
      not report('nanogpt', 'down') and not report('nanogpt', 'down', 3 * 3600))

print("\nwhat the admin page's watcher finds is told to the admins, by it alone")
watcher = {'X-Service-Token': hashlib.sha256(('p' * 32 + ':svc:admin').encode()).hexdigest()}


def health(headers=watcher, **body):
    del pushed[:]
    r = A.app.test_client().post('/chat/house-health', headers=headers, json=body)
    return r.status_code, [p[3].get('title') for p in pushed]


cam = {'what': 'admin.health.camera.what', 'family': 'admin.health.camera.family', 'params': {'name': 'Patio'}}
code, titles = health(problems=[cam])
check("a problem is one push to each admin, named in its title",
      code == 200 and len(titles) == ADMINS and 'Patio' in titles[0], (code, titles))
check("  in words from the catalogue", 'admin.health.' not in str(pushed) and '{' not in pushed[0][2], pushed)
code, titles = health(problems=[cam], over=True)
check("  and one when it is over, still saying what", len(titles) == ADMINS and 'Patio' in pushed[0][2], pushed)
code, titles = health(problems=[cam] * 5)
check("many at once are one push", len(titles) == ADMINS and '5' in titles[0], titles)
# Every check above stops at the stub; for a day the real push failed on the tags.
sent = []
with mock.patch.object(A, 'NTFY_BASE_URL', 'http://ntfy.invalid'), mock.patch.object(
        A.requests, 'post', lambda url, **kw: sent.append(kw) or mock.Mock(ok=True)):
    said = [A.send_ntfy('Tomi', 'x', tags=t) for t in (['warning'], 'bell', ['warning', 'bell'])]
    A.send_ntfy('Tomi', 'x', title='cámara')
check("an accented title is one the server can read", sent.pop()['headers']['Title'] == '=?UTF-8?B?Y8OhbWFyYQ==?=')
check("tags may be a list or a string, and reach ntfy as one header",
      said == [True] * 3 and [k['headers']['Tags'] for k in sent] == ['warning', 'bell', 'warning,bell'], (said, sent))
check("only the watcher's own texts can be sent",
      health(problems=[{**cam, 'what': 'spend.hard_title'}]) == (400, []) and health(problems='x') == (400, [])
      and health() == (400, []))
check("and only by the watcher", health(problems=[cam], headers=house) == (403, [])
      and health(problems=[cam], headers=member) == (403, []))
report('anthropic', 'credit', 7200)
out = A.app.test_client().get('/chat/house-health', headers=watcher).get_json()['providers']
check("it reads which providers are out, and since when",
      {'provider': 'anthropic', 'name': 'Anthropic', 'state': 'credit'}.items() <= next(
          p for p in out if p['provider'] == 'anthropic').items() and all(p['since'] for p in out), out)
clock_was, A.time.time = A.time.time, (lambda now=A.time.time(): now + 2 * 86400)
out = A.app.test_client().get('/chat/house-health', headers=watcher).get_json()['providers']
A.time.time = clock_was
check("  one nobody has tried for a day is not still out", out == [], out)
report('anthropic', 'ok', 600)
out = A.app.test_client().get('/chat/house-health', headers=watcher).get_json()['providers']
check("  and not one that is back", 'anthropic' not in {p['provider'] for p in out}, out)
A.time.time = real_time
for who, headers in (("a stranger", {}), ("a browser session", _h(USER4)),
                     ("another service", {'X-Service-Token': hashlib.sha256(
                         ('p' * 32 + ':svc:voice-gateway').encode()).hexdigest()})):
    r = A.app.test_client().post('/chat/provider-status', headers=headers,
                                 json={'provider': 'anthropic', 'state': 'credit'})
    check(f"{who} cannot report one", r.status_code == 403, r.status_code)

shutil.rmtree(tmp, ignore_errors=True)
print("\n%d checks failed" % len(failures) if failures else "\nall checks passed")
raise SystemExit(1 if failures else 0)
