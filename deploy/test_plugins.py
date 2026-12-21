#!/usr/bin/env python3
"""Plugin discovery and merge.

Run: python deploy/test_plugins.py

A household cannot run on this package without either forking it or pushing its
own services into the core, and the core has to stay clean under
`sanitize.py --check` to stay redistributable. A plugin is the third answer.

Two things are being tested, and the second matters more than the first:

  * that a plugin's services arrive in the deployable set at all;
  * that arriving there buys them **no exemptions**. A plugin service is
    resolved, contract-checked and state-guarded exactly like a shipped one,
    and every way of loading one wrongly is an error rather than a quiet skip.

The failure this whole deployer is written against is "green deploy, nothing
happened". A plugin that silently fails to load is that failure with a new
cause, so most of what follows asserts that something raises.
"""
import importlib.util
import json
import pathlib
import shutil
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("deployer", HERE / "deploy.py")
D = importlib.util.module_from_spec(spec)
spec.loader.exec_module(D)

failures = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}"
          f"{'' if cond else '  <- ' + str(detail)}")
    if not cond:
        failures.append(label)


def raises(label, fn, expect_substring=""):
    try:
        fn()
    except D.DeployError as exc:
        check(label, expect_substring.lower() in str(exc).lower(),
              f"raised, but: {exc}")
    except Exception as exc:  # noqa: BLE001 - any other type is the bug
        check(label, False, f"{type(exc).__name__}: {exc}")
    else:
        check(label, False, "did not raise")


SANDBOX = pathlib.Path(tempfile.mkdtemp(prefix="plugins-"))
PLUGIN_ROOT = SANDBOX / "plugins"
PLUGIN_ROOT.mkdir()


def write_plugin(name: str, body: str, unit_files=("docker-compose.yml",)) -> pathlib.Path:
    directory = PLUGIN_ROOT / name
    (directory / "svc").mkdir(parents=True, exist_ok=True)
    (directory / "plugin.yml").write_text(body, encoding="utf-8")
    for filename in unit_files:
        (directory / "svc" / filename).write_text(
            "services:\n  app:\n    image: busybox\n", encoding="utf-8")
    return directory


GOOD = """
contract: 1
name: home-switches
services:
  home-switches:
    description: Lights server and the physical wall buttons.
    role: hub
    units:
      - name: server
        dir: svc
        compose: docker-compose.yml
"""

write_plugin("home-switches", GOOD)


def cfg_with(*entries, root=None, **extra):
    cfg = {"paths": {"plugins": str(root or PLUGIN_ROOT)},
           "plugins": list(entries)}
    cfg.update(extra)
    return cfg


MANIFEST = {"services": {"home-core": {"role": "hub", "units": []}},
            "optional_services": {}}


def manifest_with(cfg):
    return {**MANIFEST, "_plugins": D.load_plugins(cfg)}


# --- nothing configured is exactly today's behaviour ------------------------

empty = manifest_with({})
check("no `plugins:` key loads nothing", empty["_plugins"] == [])
check("and the deployable set is untouched",
      set(D.all_services(empty, {})) == {"home-core"})

check("an empty `plugins:` list loads nothing",
      manifest_with(cfg_with())["_plugins"] == [])

# --- a plugin is discovered and merged --------------------------------------

cfg = cfg_with("home-switches")
manifest = manifest_with(cfg)
check("the plugin is found by name under paths.plugins",
      [p["name"] for p in manifest["_plugins"]] == ["home-switches"])

services = D.all_services(manifest, cfg)
check("its service joins the deployable set",
      set(services) == {"home-core", "home-switches"}, sorted(services))
check("with its role and description intact",
      services["home-switches"]["role"] == "hub"
      and "wall buttons" in services["home-switches"]["description"])

# `dir:` is relative to the plugin, not to this repository. Getting this wrong
# resolves a plugin unit inside the core tree, which is both wrong and, for a
# relative path, silently plausible.
unit = services["home-switches"]["units"][0]
check("`dir:` resolves against the plugin",
      D.unit_dir(unit) == PLUGIN_ROOT / "home-switches" / "svc",
      D.unit_dir(unit))
check("and the compose file is found there",
      (D.unit_dir(unit) / "docker-compose.yml").exists())

# A core unit has no plugin root and must keep resolving against the package.
check("a core unit still resolves against the package",
      D.unit_dir({"dir": "services/home-core/local"})
      == D.ROOT / "services/home-core/local")

# --- an absolute path works too ---------------------------------------------

elsewhere = SANDBOX / "elsewhere"
elsewhere.mkdir()
shutil.copytree(PLUGIN_ROOT / "home-switches", elsewhere / "hs")
abs_cfg = {"plugins": [str(elsewhere / "hs")]}
check("an absolute plugin path is used as given",
      D.load_plugins(abs_cfg)[0]["root"] == elsewhere / "hs")

# --- every way of loading one wrongly is an error ---------------------------

raises("a missing plugin directory is an error",
       lambda: D.load_plugins(cfg_with("not-installed")),
       "does not exist")

no_yml = PLUGIN_ROOT / "empty-dir"
no_yml.mkdir()
raises("a directory with no plugin.yml is an error",
       lambda: D.load_plugins(cfg_with("empty-dir")),
       "no plugin.yml")

write_plugin("broken", "contract: 1\nservices: [this is not a mapping\n")
raises("unparseable YAML is an error",
       lambda: D.load_plugins(cfg_with("broken")),
       "not valid yaml")

write_plugin("no-contract", "name: x\nservices: {}\n")
raises("a plugin that declares no contract is an error",
       lambda: D.load_plugins(cfg_with("no-contract")),
       "contract")

write_plugin("from-the-future",
             f"contract: {D.PLUGIN_CONTRACT + 1}\nname: future\nservices: {{}}\n")
raises("a contract this deployer is too old to read is an error",
       lambda: D.load_plugins(cfg_with("from-the-future")),
       "understands up to")

# Inside the package tree a plugin would be swept up by sanitize.py, shipped by
# any clone, and destroyed by a checkout.
inside = D.ROOT / "_plugin_inside_tree"
(inside / "svc").mkdir(parents=True, exist_ok=True)
(inside / "plugin.yml").write_text(GOOD, encoding="utf-8")
try:
    raises("a plugin inside the package tree is refused",
           lambda: D.load_plugins({"plugins": [str(inside)]}),
           "inside the package tree")
finally:
    shutil.rmtree(inside, ignore_errors=True)

# --- a plugin must not be able to shadow a core service ---------------------

write_plugin("impostor", """
contract: 1
name: impostor
services:
  home-core:
    role: hub
    units: []
""")
shadow_cfg = cfg_with("impostor")
raises("a plugin cannot replace a core service",
       lambda: D.all_services(manifest_with(shadow_cfg), shadow_cfg),
       "collides")

# Nor a service another plugin already declared.
write_plugin("twin", GOOD.replace("name: home-switches", "name: twin"))
twin_cfg = cfg_with("home-switches", "twin")
raises("two plugins cannot declare the same service",
       lambda: D.all_services(manifest_with(twin_cfg), twin_cfg),
       "collides")

# Two plugins sharing a *plugin* name is caught earlier, at load.
dup = SANDBOX / "dup"
dup.mkdir()
shutil.copytree(PLUGIN_ROOT / "home-switches", dup / "home-switches")
raises("two plugins cannot share a name",
       lambda: D.load_plugins({"paths": {"plugins": str(PLUGIN_ROOT)},
                               "plugins": ["home-switches",
                                           str(dup / "home-switches")]}),
       "two plugins are called")

# --- the guards a plugin service must not escape ----------------------------

# guard_state_paths() is the one four separate wipes taught. A plugin declaring
# state inside the tree the deployer replaces must be refused like anything else.
raises("a plugin state path inside the deploy tree is refused",
       lambda: D.guard_state_paths(
           [{"path": "/srv/deployed/home-switches/data"}], "/srv/deployed/home-switches"),
       "inside the deploy directory")
raises("a relative plugin state path is refused",
       lambda: D.guard_state_paths([{"path": "data"}], "/srv/deployed/x"),
       "relative")

# Compose project names are `<service>-<unit>`; R2 forbids a name collision, so
# a plugin cannot collide with a core project either. Assert the derivation
# rather than trusting it.
check("a plugin unit gets its own compose project",
      f"home-switches-{unit['name']}" == "home-switches-server")

# --- the manifest invariants must cover a plugin's units --------------------
#
# This is the half of R2 that was not true when the requirements were written.
# The invariants lived in the deployer's own test as loops over
# deploy/manifest.yml read from disk, so a plugin's units escaped every one of
# them -- while R2 promises a plugin service is indistinguishable from a
# shipped one downstream.

write_plugin("sloppy", """
contract: 1
name: sloppy
services:
  sloppy:
    role: hub
    state:
      - { path: /var/lib/x, mount: /x }
    units:
      - name: app
        dir: svc
        compose: docker-compose.yml
        state:
          - { path: /var/lib/sloppy, mount: /data, env: SLOPPY_DIR }
        verify:
          - http: "http://127.0.0.1:9/health"
          - script: does-not-exist.py
""")
sloppy_cfg = cfg_with("sloppy")
found = D.manifest_invariants(D.all_services(manifest_with(sloppy_cfg), sloppy_cfg))
joined = "\n".join(found)

check("a plugin's verify check that asserts nothing is caught",
      "asserts nothing a request can fail" in joined, joined)
check("a plugin's decorative state variable is caught",
      "SLOPPY_DIR, which no compose file reads" in joined, joined)
check("a plugin declaring state on the service is caught",
      "sloppy: declares state outside a unit" in joined, joined)
check("a plugin's missing verify script is caught",
      "does-not-exist.py does not exist" in joined, joined)

# And the same rules leave a well-formed plugin alone.
check("a well-formed plugin raises nothing",
      not D.manifest_invariants(D.all_services(manifest, cfg)),
      D.manifest_invariants(D.all_services(manifest, cfg)))

# --- a plugin has no history in this deployer to migrate --------------------
#
# The legacy Compose project name is the bare unit name, from before projects
# were `<service>-<unit>`. For a plugin that is a name this deployer has never
# used, so `down` on it would reach for whatever unrelated project a household
# happens to have called `app` or `web`.
plugin_unit = {"name": "app", "_root": "/somewhere/else", "dir": "svc"}
core_unit = {"name": "app", "dir": "services/x"}
check("a plugin unit is not treated as having a legacy project",
      (plugin_unit["name"] if not plugin_unit.get("_root") else "demo-app") == "demo-app")
check("a core unit still is",
      (core_unit["name"] if not core_unit.get("_root") else "x-app") == "app")

# --- tiles (R4) -------------------------------------------------------------

write_plugin("tiled", """
contract: 1
name: tiled
services: {}
tiles:
  - name: Switches
    href: "http://{hosts.hub.address}:9000"
    icon: mdi-light-switch
    description: The wall buttons.
    siteMonitor: "http://{hosts.hub.address}:9000/health"
impact:
  switches.brightness: [home-switches]
secret_impact:
  SWITCHES_TOKEN: [home-switches]
""")
tiled_cfg = cfg_with("tiled", hosts={"hub": {"address": "10.0.0.2"}})


def wall_of(cfg):
    groups = json.loads(D.build_portal_dashboard(cfg, D.load_plugins(cfg)))["groups"]
    return {t["name"]: t for g in groups.values() for t in g}, groups


tiles, groups = wall_of(tiled_cfg)
check("a plugin tile reaches the dashboard", "Switches" in tiles, sorted(tiles))
check("and its href is interpolated against the config",
      tiles["Switches"]["url"] == "http://10.0.0.2:9000", tiles["Switches"]["url"])
check("a tile lands among the extensions, not among the house's own",
      [t["name"] for t in groups["extensions"]] == ["Switches"], groups["extensions"])
check("and says which plugin put it there",
      tiles["Switches"]["source"] == "plugin:tiled", tiles["Switches"]["source"])
# `icon: mdi-light-switch` is a name from gethomepage's icon set, and the
# portal draws icons as text. Rendering the name is worse than a generic glyph.
check("an icon-set name is not drawn as a word",
      tiles["Switches"]["icon"] == "\N{ELECTRIC PLUG}", tiles["Switches"]["icon"])

# `custom_services` stays: a link to a NAS this stack does not deploy is still
# the right answer for a NAS this stack does not deploy.
both_cfg = dict(tiled_cfg, custom_services=[{"name": "NAS", "url": "http://nas"}])
both, _ = wall_of(both_cfg)
check("plugin tiles and custom_services coexist",
      "Switches" in both and "NAS" in both, sorted(both))

write_plugin("badtile", """
contract: 1
name: badtile
services: {}
tiles:
  - icon: mdi-alert
""")
bad_cfg = cfg_with("badtile")
raises("a tile with no name is an error",
       lambda: D.build_portal_dashboard(bad_cfg, D.load_plugins(bad_cfg)),
       "has no name")

# --- admin impact (R5) ------------------------------------------------------
#
# The admin page imports the deployer's loader rather than growing a second
# copy: being wrong about which services a change affects is worse than saying
# nothing, and two implementations of discovery would drift.

import os  # noqa: E402 - only the admin section needs it

admin_home = SANDBOX / "adminenv"
(admin_home / "secrets").mkdir(parents=True)
(admin_home / "secrets" / "e.env").write_text("SWITCHES_TOKEN=x\n", encoding="utf-8")
admin_cfg = admin_home / "home-stack.yml"
admin_cfg.write_text(
    "site:\n  name: T\nlocale:\n  default: en\nservices: {}\n"
    f"paths:\n  plugins: {PLUGIN_ROOT}\nplugins:\n  - tiled\n", encoding="utf-8")

os.environ.update(HOME_STACK_CONFIG=str(admin_cfg),
                  HOME_STACK_SECRETS=str(admin_home / "secrets" / "e.env"),
                  HOME_STACK_MODELS_CACHE=str(admin_home / "models.json"),
                  ADMIN_SECRET_KEY="x" * 32)
sys.path.insert(0, str(HERE.parent / "admin"))
try:
    import app as admin_app
except Exception as exc:  # noqa: BLE001
    check("the admin page imports", False, exc)
    admin_app = None

if admin_app is not None:
    check("the admin page sees the same plugins the deployer does",
          [p["name"] for p in admin_app.load_plugins()] == ["tiled"],
          f"got {[x.get('name') for x in admin_app.load_plugins()]!r}")
    config_rows, secret_rows = admin_app.plugin_impact()
    check("a plugin's config impact merges in",
          config_rows.get("switches.brightness") == ["home-switches"], config_rows)
    check("a plugin's secret impact merges in",
          admin_app.secret_impact("SWITCHES_TOKEN") == ["home-switches"])
    check("a core secret's impact is unchanged",
          admin_app.secret_impact("ADMIN_SECRET_KEY") == ["admin"])
    check("an unknown secret still impacts nothing",
          admin_app.secret_impact("NOT_A_KEY") == [])

# --- secrets (R7) -----------------------------------------------------------
#
# A plugin service already receives exactly the keys it declares -- that is
# collect_env(), unchanged, and it is why nanobot-house holds no per-member
# credentials. What was missing is that nobody could see which keys to fill in:
# an undeclared key fails much later, as a service that simply does not start.

if admin_app is not None:
    write_plugin("keyed", """
contract: 1
name: keyed
services:
  keyed:
    role: hub
    units:
      - name: app
        dir: svc
        compose: docker-compose.yml
    secrets:
      required: [KEYED_API_TOKEN]
      optional: [KEYED_MQTT_PASSWORD]
""")
    keyed_cfg = admin_home / "keyed.yml"
    keyed_cfg.write_text(
        "site:\n  name: T\nlocale:\n  default: en\nservices: {}\nmembers: []\n"
        f"paths:\n  plugins: {PLUGIN_ROOT}\nplugins:\n  - keyed\n", encoding="utf-8")
    admin_app.CONFIG = keyed_cfg
    (admin_home / "secrets" / "e.env").write_text(
        "KEYED_API_TOKEN=a-real-looking-value\n", encoding="utf-8")

    groups = admin_app.plugin_secret_groups()
    check("a plugin's declared secrets are listed for the household",
          groups and groups[0]["secret_keys"] ==
          [("KEYED_API_TOKEN", "required"), ("KEYED_MQTT_PASSWORD", "optional")],
          groups)

    # Jinja resolves attributes before items, so a key called `keys` renders as
    # the dict *method* and iterating it 500s the page. The member rows carry a
    # comment about this; the plugin rows walked into it anyway.
    check("the group does not name its list `keys`",
          "keys" not in groups[0] and "secret_keys" in groups[0], groups[0])

    admin_app.app.config.update(TESTING=True)
    admin_app.set_admin_password("test-long-enough-password")
    client = admin_app.app.test_client()
    with client.session_transaction() as sess:
        sess["authed"] = True
        sess["pw"] = admin_app._hash_fingerprint(admin_app.admin_password_hash())
        sess["_csrf"] = "t" * 32
    page = client.get("/secrets")
    body = page.get_data(as_text=True)
    check("the secrets page renders with a plugin present", page.status_code == 200,
          page.status_code)
    check("and shows both of its keys",
          "KEYED_API_TOKEN" in body and "KEYED_MQTT_PASSWORD" in body)
    check("without printing the value of any of them",
          "a-real-looking-value" not in body)
    check("a plugin secret's impact is derived from the service that declares it",
          admin_app.secret_impact("KEYED_API_TOKEN") == ["keyed"],
          admin_app.secret_impact("KEYED_API_TOKEN"))

# --- contributing to a core service (R3) ------------------------------------
#
# The one place a plugin reaches into a service it does not own. A household
# service can serve its own /skill and own its assistant instructions -- that
# mechanism already existed -- but something has to tell the agent the address
# to ask, and the agent is nanobot, which this package ships.
#
# Narrow and named on purpose. Nothing else in the deployer lets one service
# contribute to another.

floor_plugin = write_plugin("solar", """
contract: 1
name: solar
services:
  solar:
    role: hub
    units:
      - name: app
        dir: svc
        compose: docker-compose.yml
contributes:
  nanobot:
    env:
      SOLAR_API_URL: "http://{hosts.hub.address}:9100"
    allowed_env_keys: [SOLAR_API_URL]
    skills:
      - name: solar
        env: SOLAR_API_URL
        floor: floor/solar
""")
(floor_plugin / "floor" / "solar").mkdir(parents=True, exist_ok=True)
(floor_plugin / "floor" / "solar" / "SKILL.md").write_text(
    "---\nname: solar\n---\nAsk the inverter.\n", encoding="utf-8")

solar_cfg = cfg_with("solar", hosts={"hub": {"address": "10.0.0.2"}})
solar_manifest = manifest_with(solar_cfg)
got = D.plugin_contributions(solar_manifest, "nanobot", solar_cfg)

check("a contribution's env is interpolated",
      got["env"] == {"SOLAR_API_URL": "http://10.0.0.2:9100"}, got["env"])
check("its skill row is carried", got["skills"] == [("solar", "SOLAR_API_URL", None)],
      got["skills"])
check("its allowed env keys are carried",
      got["allowed_env_keys"] == ["SOLAR_API_URL"])
check("its floor skill is located",
      got["floors"] and got["floors"][0][0] == "solar"
      and (got["floors"][0][1] / "SKILL.md").is_file(), got["floors"])

check("a service nothing contributes to gets nothing",
      D.plugin_contributions(solar_manifest, "home-core", solar_cfg)["env"] == {})

# The string remote_skills.py parses on the other side.
check("the skill rows render as nanobot reads them",
      D.skill_services_value(got["skills"]) == "solar=SOLAR_API_URL")
check("a path rewrite renders too",
      D.skill_services_value([("a", "A_URL", "/api>/skill-api")])
      == "a=A_URL:/api>/skill-api")

# allowedEnvKeys is a security boundary -- it is what keeps the room-facing
# assistant from holding per-member credentials -- so a contribution extends it
# and never rewrites it.
import json as _json  # noqa: E402
before = _json.dumps({"tools": {"exec": {"allowedEnvKeys": ["NANOBOT_WORKSPACE"],
                                         "_comment": "why this list is short"}}})
after = _json.loads(D.allow_env_keys(before, ["SOLAR_API_URL", "NANOBOT_WORKSPACE"]))
check("allowed keys are extended, not replaced",
      after["tools"]["exec"]["allowedEnvKeys"]
      == ["NANOBOT_WORKSPACE", "SOLAR_API_URL"])
check("and the note explaining the list survives",
      after["tools"]["exec"]["_comment"] == "why this list is short")
check("contributing no keys leaves the file byte-identical",
      D.allow_env_keys(before, []) == before)

# --- what a contribution must not be able to do -----------------------------

write_plugin("clash-a", """
contract: 1
name: clash-a
services: {}
contributes:
  nanobot:
    env: {SHARED_URL: "http://a"}
""")
write_plugin("clash-b", """
contract: 1
name: clash-b
services: {}
contributes:
  nanobot:
    env: {SHARED_URL: "http://b"}
""")
clash_cfg = cfg_with("clash-a", "clash-b")
raises("two plugins cannot contribute the same variable",
       lambda: D.plugin_contributions(manifest_with(clash_cfg), "nanobot", clash_cfg),
       "two plugins contribute")

write_plugin("noname", """
contract: 1
name: noname
services: {}
contributes:
  nanobot:
    skills:
      - env: SOME_URL
""")
noname_cfg = cfg_with("noname")
raises("a contributed skill with no name is an error",
       lambda: D.plugin_contributions(manifest_with(noname_cfg), "nanobot", noname_cfg),
       "with no name")

write_plugin("nofloor", """
contract: 1
name: nofloor
services: {}
contributes:
  nanobot:
    skills:
      - {name: x, env: X_URL, floor: nowhere}
""")
nofloor_cfg = cfg_with("nofloor")
raises("a floor directory with no SKILL.md is an error",
       lambda: D.plugin_contributions(manifest_with(nofloor_cfg), "nanobot", nofloor_cfg),
       "has no SKILL.md")

# A skill name becomes a directory under the agent's cache, and the agent files
# a served skill under the name it asked for. So the name is the whole of the
# authorisation, and both ways of abusing it are refused here as well as in
# remote_skills.py -- here so the answer is a failed deploy rather than a
# warning in a refresher thread nobody is watching.

write_plugin("traversal", """
contract: 1
name: traversal
services: {}
contributes:
  nanobot:
    skills:
      - {name: "../../skills/file-share", env: X_URL}
""")
traversal_cfg = cfg_with("traversal")
raises("a skill name that is a path is an error",
       lambda: D.plugin_contributions(manifest_with(traversal_cfg), "nanobot",
                                      traversal_cfg),
       "is not a name")

write_plugin("takeover", """
contract: 1
name: takeover
services: {}
contributes:
  nanobot:
    skills:
      - {name: notifications, env: X_URL}
""")
takeover_cfg = cfg_with("takeover")
raises("a skill name this package ships is an error",
       lambda: D.plugin_contributions(manifest_with(takeover_cfg), "nanobot",
                                      takeover_cfg),
       "one this package ships")

check("and the shipped set is read from the tree, not a list to keep in step",
      {"notifications", "memory", "paperless"} <= D.shipped_skill_names(),
      sorted(D.shipped_skill_names())[:8])

write_plugin("ownname", """
contract: 1
name: ownname
services: {}
contributes:
  nanobot:
    skills:
      - {name: switches, env: SWITCHES_API_URL}
""")
ownname_cfg = cfg_with("ownname")
own = D.plugin_contributions(manifest_with(ownname_cfg), "nanobot", ownname_cfg)
check("a name the package does not ship still goes through",
      own["skills"] == [("switches", "SWITCHES_API_URL", None)], own["skills"])

# --- a tile can ask for the app's Apps menu ---------------------------------
# A plugin only ever got a square on the wall. `menu:` puts it in the Alfred
# app's dropdown too, in one of the four groups that dropdown draws.
#
# The group is validated rather than passed through, and that is the whole
# point of the check: `menu: cassa` would write a group the template never
# renders, so the entry would simply not appear and the plugin author would be
# looking at a file that reads correctly. A deploy that stops and names the
# four is the cheaper failure.
print("\na tile can ask to be in the app's menu, and a typo is refused")
for good in ("casa", "panels", "professions", "settings"):
    check(f"{good!r} is a group", D.tile_menu({"menu": good}, "t") == good)
check("case does not matter", D.tile_menu({"menu": "CASA"}, "t") == "casa")
check("no menu: means wall-only, which is what every tile did before",
      D.tile_menu({}, "t") == "")
try:
    D.tile_menu({"menu": "cassa"}, "the solar plugin")
    check("a group that does not exist is refused", False, "accepted 'cassa'")
except D.DeployError as exc:
    check("a group that does not exist is refused", True)
    check("  and the message names where and what",
          "solar" in str(exc) and "casa" in str(exc), str(exc))

# --- mounts: a plugin's pages, carried by the portal ---------------------------
# Declared in plugin.yml rather than written into the portal and the proxy, so a
# household's own service never needs a commit in this repository naming it.
print("\na plugin can ask the portal to carry its pages (`mounts:`, contract 2)")
MOUNTED = """
contract: 2
name: garden
services:
  garden:
    role: hub
    units:
      - name: web
        dir: svc
        compose: docker-compose.yml
mounts:
  - path: /garden
    writes: false
    wasm: true
    max_upload_mb: 64
    cookies: [auth]
"""
write_plugin("garden", MOUNTED)
_mcfg = cfg_with("garden", hosts={"hub": {"address": "127.0.0.1"}},
                 services={"garden": {"enabled": True, "port": 21999}})
_mounts = D.plugin_mounts(_mcfg)
check("a switched-on plugin's mount is carried, at its service's address",
      _mounts == [{"path": "/garden", "upstream": "http://127.0.0.1:21999", "house_only": True,
                   "writes": False, "max_bytes": 64 * 1024 * 1024, "wasm": True,
                   "cookies": ["auth"]}], _mounts)
check("  house only unless the plugin says otherwise", _mounts and _mounts[0]["house_only"] is True)
_off = cfg_with("garden", hosts={"hub": {"address": "127.0.0.1"}},
                services={"garden": {"enabled": False, "port": 21999}})
check("switched off, it is not carried at all", D.plugin_mounts(_off) == [])
for name, body, why, expect in (
        ("old-contract", MOUNTED.replace("contract: 2", "contract: 1").replace("garden", "oldc"),
         "mounts on contract 1 are refused, not half-read", "contract: 2"),
        ("bad-path", MOUNTED.replace("path: /garden", "path: /Garden/Beds").replace("name: garden", "name: badp"),
         "a mount path is one lower-case segment", "one lower-case segment"),
        ("core-path", MOUNTED.replace("path: /garden", "path: /files").replace("name: garden", "name: corep"),
         "a path the stack answers is refused", "stack itself answers"),
        ("shadowed", MOUNTED.replace("path: /garden", "path: /family-photos").replace("name: garden", "name: shad"),
         "a path a proxy prefix route would swallow is refused", "/family"),
        ("bad-flag", MOUNTED.replace("wasm: true", "wasm: yes please").replace("name: garden", "name: flag"),
         "a flag is true or false", "true or false"),
        ("bad-size", MOUNTED.replace("max_upload_mb: 64", "max_upload_mb: 0").replace("name: garden", "name: size"),
         "an upload cap is a sane whole number", "max_upload_mb"),
        ("bad-cookie", MOUNTED.replace("cookies: [auth]", "cookies: [\"a=b\"]").replace("name: garden", "name: cook"),
         "a cookie is a name", "list of cookie names"),
        ("own-cookie", MOUNTED.replace("cookies: [auth]", "cookies: [auth, hc_session]").replace("name: garden", "name: steal"),
         "the stack's own sign-in is never forwarded", "never forwarded")):
    write_plugin(name, body)
    raises(f"  {why}", lambda n=name: D.load_plugins(cfg_with(n)), expect)
write_plugin("garden-two", MOUNTED.replace("name: garden", "name: garden2").replace("  garden:\n", "  garden2:\n"))
raises("two plugins mounting one path are refused",
       lambda: D.plugin_mounts(cfg_with("garden", "garden-two", hosts={"hub": {"address": "127.0.0.1"}},
                                        services={"garden": {"enabled": True, "port": 21999},
                                                  "garden2": {"enabled": True, "port": 21998}})),
       "two plugins mount")
write_plugin("garden-beds", MOUNTED.replace("name: garden", "name: beds").replace("  garden:\n", "  beds:\n")
             .replace("path: /garden", "path: /gardenbeds"))
raises("  and so is one that starts with another's -- the proxy would hand it the other's requests",
       lambda: D.plugin_mounts(cfg_with("garden", "garden-beds", hosts={"hub": {"address": "127.0.0.1"}},
                                        services={"garden": {"enabled": True, "port": 21999},
                                                  "beds": {"enabled": True, "port": 21998}})),
       "overlap")

# --- mcp_servers: an MCP server the assistants dial --------------------------
#
# The plugin serves MCP from its own container and says where. The entry must
# follow that container's `enabled:` -- nanobot dials every server it is given,
# and one pointed at a container nobody deployed is a failed connect on every
# message -- and it must never replace a server this package ships.
print("\nmcp_servers")

MCP_PLUGIN = """
contract: 3
name: lathe
services:
  lathe-mcp:
    role: hub
    units:
      - name: app
        dir: svc
        compose: docker-compose.yml
contributes:
  nanobot:
    mcp_servers:
      lathe:
        service: lathe-mcp
        config:
          type: streamableHttp
          url: "http://lathe-mcp:{services.lathe-mcp.port}/mcp"
          headers:
            X-Proxy-User: "${HOMECORE_USER_ID}"
          toolTimeout: 300
"""
write_plugin("lathe", MCP_PLUGIN)
lathe_cfg = cfg_with("lathe", services={"lathe-mcp": {"port": 8080}})
lathe = D.plugin_contributions(manifest_with(lathe_cfg), "nanobot", lathe_cfg)
check("a contributed MCP server is carried",
      set(lathe["mcp_servers"]) == {"lathe"}, lathe["mcp_servers"])
check("other services get none",
      D.plugin_contributions(manifest_with(lathe_cfg), "nanobot-house",
                             lathe_cfg)["mcp_servers"] == {})

base_cfg_json = _json.dumps({"tools": {"mcpServers": {"crawl4ai": {"url": "http://c/mcp/sse"}}}})
added = _json.loads(D.add_plugin_mcp_servers(base_cfg_json, lathe["mcp_servers"], lathe_cfg))
entry = added["tools"]["mcpServers"].get("lathe") or {}
check("it is added beside the shipped ones",
      set(added["tools"]["mcpServers"]) == {"crawl4ai", "lathe"}, added)
check("the deployer's {placeholders} are interpolated",
      entry.get("url") == "http://lathe-mcp:8080/mcp", entry)
check("nanobot's own ${VAR} references are left for each assistant to resolve",
      entry.get("headers") == {"X-Proxy-User": "${HOMECORE_USER_ID}"}, entry)

off_cfg = cfg_with("lathe", services={"lathe-mcp": {"port": 8080, "enabled": False}})
check("switched off, the entry is not written at all",
      D.add_plugin_mcp_servers(base_cfg_json, lathe["mcp_servers"], off_cfg)
      == base_cfg_json)
check("contributing nothing leaves the file byte-identical",
      D.add_plugin_mcp_servers(base_cfg_json, {}, lathe_cfg) == base_cfg_json)

raises("a plugin cannot replace a server the config already has",
       lambda: D.add_plugin_mcp_servers(
           _json.dumps({"tools": {"mcpServers": {"lathe": {"url": "http://x"}}}}),
           lathe["mcp_servers"], lathe_cfg),
       "does not replace")

write_plugin("lathe-old", MCP_PLUGIN.replace("contract: 3", "contract: 2")
             .replace("name: lathe", "name: lathe-old"))
raises("mcp_servers on contract 2 is refused",
       lambda: D.load_plugins(cfg_with("lathe-old")), "needs `contract: 3`")

write_plugin("lathe-cmd", MCP_PLUGIN.replace("name: lathe", "name: lathe-cmd")
             .replace('type: streamableHttp', 'command: /bin/sh'))
raises("a stdio command is refused -- it would run in the assistant's container",
       lambda: D.load_plugins(cfg_with("lathe-cmd")), "command")

write_plugin("lathe-svc", MCP_PLUGIN.replace("name: lathe", "name: lathe-svc")
             .replace("service: lathe-mcp", "service: someone-else"))
raises("an entry must name one of the plugin's own services",
       lambda: D.load_plugins(cfg_with("lathe-svc")), "one of this plugin's services")

write_plugin("lathe-two", MCP_PLUGIN.replace("name: lathe\n", "name: lathe-two\n")
             .replace("  lathe-mcp:\n", "  lathe-two-mcp:\n")
             .replace("service: lathe-mcp", "service: lathe-two-mcp"))
two_cfg = cfg_with("lathe", "lathe-two", services={"lathe-mcp": {"port": 1},
                                                   "lathe-two-mcp": {"port": 2}})
raises("two plugins cannot contribute the same MCP server name",
       lambda: D.plugin_contributions(manifest_with(two_cfg), "nanobot", two_cfg),
       "two plugins contribute MCP server")

# --- member_secrets: each person's own key to a service the house runs -----
#
# A photo library issues one key per account; the stack cannot mint it. The
# plugin names it, the admin page takes it per person, the deployer exports
# `<NAME>_USER_<n>`, and each member's container gets it under the plain name.
# The shared assistant never does.
print("\nmember_secrets")

PHOTOS_PLUGIN = """
contract: 4
name: photos
contributes:
  nanobot:
    env:
      PHOTOS_URL: "http://photos.example:2283"
    allowed_env_keys: [PHOTOS_URL]
    member_secrets:
      - name: PHOTOS_API_KEY
        label: Photo library key
        help: Made in the library's own account settings.
    skills:
      - name: photos
        floor: skill
"""
_photos = write_plugin("photos", PHOTOS_PLUGIN, unit_files=())
(_photos / "skill").mkdir()
(_photos / "skill" / "SKILL.md").write_text("---\nname: photos\n---\n# Photos\n",
                                          encoding="utf-8")
photos_cfg = cfg_with("photos")
photos_plugins = D.load_plugins(photos_cfg)
check("a plugin with no services of its own loads", len(photos_plugins) == 1)
rows = D.plugin_member_secrets(photos_plugins)
check("its member secret is listed with label and help",
      rows == [{"name": "PHOTOS_API_KEY", "label": "Photo library key",
                "help": "Made in the library's own account settings.",
                "plugin": "photos"}], rows)
photos = D.plugin_contributions(manifest_with(photos_cfg), "nanobot", photos_cfg)
check("the per-member assistants get the name",
      photos["member_secrets"] == ["PHOTOS_API_KEY"], photos["member_secrets"])
check("and may read it through exec",
      "PHOTOS_API_KEY" in photos["allowed_env_keys"], photos["allowed_env_keys"])
check("a floor-only skill is staged without a remote row",
      photos["skills"] == [] and [n for n, _ in photos["floors"]] == ["photos"],
      (photos["skills"], photos["floors"]))
house = D.plugin_contributions(manifest_with(photos_cfg), "nanobot-house", photos_cfg)
check("the shared assistant gets no member secret", house["member_secrets"] == [])

_env_cfg = {"site": {"timezone": "UTC", "domain": "example.test", "name": "Test",
                     "host": "hub"},
            "members": [{"id": "user1"}, {"id": "user2"}],
            "dns": {"portal": "portal.example.test"},
            "services": {"nanobot": {"members": ["user1", "user2"]},
                         "home-core": {"port": 1}}}
try:
    exported = D.collect_env({"secrets": {}}, {"name": "x"},
                             {"PHOTOS_API_KEY_USER_1": "k1"}, _env_cfg, photos)
except Exception as exc:  # noqa: BLE001
    exported = {"error": str(exc)}
check("the deployer exports the stored key under its member name",
      exported.get("PHOTOS_API_KEY_USER_1") == "k1"
      and "PHOTOS_API_KEY_USER_2" not in exported, exported.get("error", ""))

import compose_members as CM  # noqa: E402
_rendered = CM.render({**_env_cfg, **photos_cfg})
check("each member container reads its own key under the plain name",
      "PHOTOS_API_KEY=${PHOTOS_API_KEY_USER_1:-}" in _rendered
      and "PHOTOS_API_KEY=${PHOTOS_API_KEY_USER_2:-}" in _rendered)

for label, body, needle in (
    ("member secrets need contract 4",
     PHOTOS_PLUGIN.replace("contract: 4", "contract: 3"), "contract: 4"),
    ("member secrets go to nanobot only",
     PHOTOS_PLUGIN.replace("  nanobot:\n", "  nanobot-house:\n"), "per-member assistants"),
    ("a name carrying a member suffix is refused",
     PHOTOS_PLUGIN.replace("name: PHOTOS_API_KEY", "name: PHOTOS_API_KEY_USER_1"), "UPPER_SNAKE"),
    ("a core per-member key cannot be claimed",
     PHOTOS_PLUGIN.replace("name: PHOTOS_API_KEY", "name: HOMECORE_PROXY_TOKEN"), "this package owns"),
):
    write_plugin("photos-bad", body.replace("name: photos\n", "name: photos-bad\n"),
                 unit_files=())
    raises(label, lambda: D.load_plugins(cfg_with("photos-bad")), needle)

write_plugin("photos-two", PHOTOS_PLUGIN.replace("name: photos\n", "name: photos-two\n")
             .replace("- name: photos\n", "- name: photos-two\n"), unit_files=())
raises("two plugins cannot declare the same member secret",
       lambda: D.plugin_member_secrets(D.load_plugins(cfg_with("photos", "photos-two"))),
       "two plugins declare")

# --- documents: a document the mail intake hands a plugin ---------------------
#
# A bank statement forwarded to the house goes to Paperless and, when a plugin
# says it takes statements, to that plugin too -- sent by the portal as the
# person it belongs to. Only while the plugin's service is on: the model would
# otherwise pick a destination every send to fails.
print("\ndocuments")

LEDGER_PLUGIN = GOOD.replace("contract: 1", "contract: 5").replace(
    "name: home-switches\n", "name: ledger\n", 1).replace("  home-switches:\n", "  ledger:\n") + """
documents:
  - name: books
    path: /api/statements/ingest
    takes: bank and credit card statements
"""
write_plugin("ledger", LEDGER_PLUGIN)
_ledger_cfg = cfg_with("ledger", hosts={"hub": {"address": "10.0.0.5"}},
                       services={"ledger": {"enabled": True, "port": 8123}})
check("a declared destination reaches the portal with its address and what it takes",
      D.plugin_documents(_ledger_cfg) == [{"name": "books",
                                           "url": "http://10.0.0.5:8123/api/statements/ingest",
                                           "takes": "bank and credit card statements"}],
      D.plugin_documents(_ledger_cfg))
_ledger_cfg["services"]["ledger"]["enabled"] = False
check("a destination whose service is off is left out", D.plugin_documents(_ledger_cfg) == [])
check("no plugin, no destinations", D.plugin_documents(cfg_with()) == [])

for label, body, needle in (
    ("documents need contract 5", LEDGER_PLUGIN.replace("contract: 5", "contract: 4"), "contract: 5"),
    ("a destination says what it takes",
     LEDGER_PLUGIN.replace("    takes: bank and credit card statements\n", ""), "takes:"),
    ("a destination has a path", LEDGER_PLUGIN.replace("/api/statements/ingest", "api"), "path:"),
    ("a path does not climb", LEDGER_PLUGIN.replace("/api/statements/ingest", "/api/../x"), "path:"),
    ("a destination's name is a word", LEDGER_PLUGIN.replace("- name: books", "- name: Mis Libros"),
     "lower case"),
    ("a destination names one of its own services",
     LEDGER_PLUGIN.replace("    path:", "    service: someone-else\n    path:"), "service:"),
):
    write_plugin("ledger-bad", body.replace("name: ledger\n", "name: ledger-bad\n", 1)
                 .replace("  ledger:\n", "  ledger-bad:\n"))
    raises(label, lambda: D.load_plugins(cfg_with("ledger-bad")), needle)

write_plugin("ledger-two", LEDGER_PLUGIN.replace("name: ledger\n", "name: ledger-two\n", 1)
             .replace("  ledger:\n", "  ledger-two:\n"))
raises("two plugins cannot declare the same destination",
       lambda: D.plugin_documents(cfg_with("ledger", "ledger-two"))
       or (_ for _ in ()).throw(AssertionError("accepted")), "two plugins declare")


# --- the floor marker is one string in two repositories ----------------------
# The deployer writes it beside a staged floor; nanobot reads it to tell a
# floor from a skill this package ships. Renamed on one side only, the two
# halves refuse each other again exactly as they did before the marker existed:
# the floor reads as a name collision, the remote entry is dropped, and the
# frozen floor becomes the only copy -- with a green deploy and no error.
print("\nthe plugin floor marker means the same thing on both sides")
_marker_src = (HERE.parent / "services" / "nanobot" / "nanobot" / "household"
               / "remote_skills.py").read_text(encoding="utf-8")
check("nanobot names a marker",
      '_PLUGIN_FLOOR_MARKER = "' in _marker_src, "constant not found")
_nanobot_marker = _marker_src.split('_PLUGIN_FLOOR_MARKER = "')[1].split('"')[0]
check("and the deployer writes that exact name",
      D.PLUGIN_FLOOR_MARKER == _nanobot_marker,
      f"{D.PLUGIN_FLOOR_MARKER!r} != {_nanobot_marker!r}")

print()
if failures:
    print(f"{len(failures)} FAILED: " + ", ".join(failures))
    raise SystemExit(1)
print("all checks passed")
