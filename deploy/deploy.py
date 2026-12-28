#!/usr/bin/env python3
"""Deploy the home stack.

This is what replaced Jenkins. It reads config/home-stack.yml for where things
go and deploy/manifest.yml for how they get there, ships the service directory
to the target host over ssh, brings the compose project up, and then proves the
service answers before it calls the deploy done.

    ./home-stack list                 what exists, where it runs, if it's on
    ./home-stack deploy                  everything enabled, in dependency order
    ./deploy/deploy.py home-core nanobot     just these
    ./home-stack plan        print the plan, touch nothing
    ./deploy/deploy.py home-core --only proxy   one unit of one service

A push is not a deploy: nothing here is triggered by a commit. That was true of
the Jenkins jobs too and is worth keeping — say a change is merged and waiting,
never shipped, until this has run.
"""

from __future__ import annotations

import argparse
import base64
import fnmatch
import hashlib
import json
import os
import ipaddress
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ollama_instances  # noqa: E402  (cloud.ollama.instances)

def _reexec_into_venv() -> None:
    """Re-run under the installer's virtualenv if PyYAML is missing here.

    install.sh creates .venv and installs PyYAML into it, but every script in
    this package is documented and shipped as `./deploy/deploy.py` with a
    `#!/usr/bin/env python3` line. On a host without system PyYAML that made the
    first command in the installer's own summary fail, with a hint to pip
    install -- which a PEP 668 distro then refuses as externally managed. Both
    remedies were dead ends, so find the venv instead.
    """
    venv_python = Path(__file__).resolve().parent.parent / ".venv" / "bin" / "python"
    if venv_python.exists() and Path(sys.executable).resolve() != venv_python.resolve():
        os.execv(str(venv_python), [str(venv_python), *sys.argv])


try:
    import yaml
except ImportError:
    _reexec_into_venv()
    sys.exit(
        "PyYAML is missing and no .venv was found.\n"
        "Run ./home-stack install, which creates one."
    )

ROOT = Path(__file__).resolve().parent.parent
# Overridable, because the admin container mounts the *live* config and
# secrets at /state and exports these -- the copies baked into its image at
# build time are stale the moment the page saves anything. Hardcoding the paths
# meant Deploy from the admin page applied the build-time config and reported
# success, while the change a person just saved never reached a container.
MANIFEST = ROOT / "deploy" / "manifest.yml"


def _config_path() -> Path:
    """The site config that is actually authoritative.

    The same two-copy problem the credentials file has, and the same answer.
    `config/home-stack.yml` in the checkout is the seed: the admin unit copies
    it to `{paths.config}` on its first deploy and never again, because the
    page owns it afterwards and re-seeding would throw away what somebody set.

    So the deployed copy is the current one, and reading the seed instead means
    a shell deploy and a page deploy disagree about the household's own
    settings. That is not hypothetical: `paths.media` was changed on the admin
    page to /mnt/data/smart-bot while the checkout still said /mnt/data, and
    the next `./home-stack deploy home-cameras` from a shell would have pointed
    the camera wall at an empty directory and orphaned 115 GB of recordings --
    green, with nothing to notice.

    Prefer the deployed copy when it exists. HOME_STACK_CONFIG still wins over
    both, which is what the tests and the admin container set.
    """
    override = os.environ.get("HOME_STACK_CONFIG")
    if override:
        return Path(override)
    seed = ROOT / "config" / "home-stack.yml"
    try:
        cfg = yaml.safe_load(seed.read_text()) or {}
        live = Path((cfg.get("paths") or {}).get(
            "config", "/var/lib/home-stack/config")) / "home-stack.yml"
    except Exception:                                       # noqa: BLE001
        return seed
    return live if live.is_file() else seed


CONFIG = _config_path()


def write_in_place(tmp: Path, target: Path) -> None:
    """Move `tmp`'s bytes into `target` without changing target's inode.

    For `CONFIG` and the secrets file, and only because of what they are: both
    are **bind-mounted as single files** into the containers that read them, so
    the inode at that path is the identity every container resolved once at
    start and will never resolve again.

    A rename replaces the inode. On the host it succeeds and leaves every
    running container reading the file that used to be there -- the change is
    on disk, the page shows the old value, and nothing reports the difference.
    Inside a container the same rename raises EBUSY instead, which is at least
    loud. Neither is what a config write should do, so neither is what happens:
    the destination is opened and written, and it stays the same file.

    The cost is that a reader arriving mid-write can see a partial file, where
    a rename would have shown it strictly the old or the new one. That is
    accepted deliberately. `tmp` is fully serialised and validated before this
    is called, so the window is a single write of a known-good buffer and a
    failure in it raises. The alternative failure is silent and lasts until
    somebody recreates a container.

    `admin/app.py` carries the twin of this, for the same two files. They are
    apart because the admin page loads this module lazily and may not have it
    when it needs to save.
    """
    data = tmp.read_bytes()
    try:
        target.write_bytes(data)
    finally:
        tmp.unlink(missing_ok=True)


def config_divergence() -> str:
    """What the checkout says that the deployed copy does not, or "".

    Said out loud rather than resolved silently. Preferring the deployed copy
    is right -- it is the one the page edits and the one containers read -- but
    it makes a hand edit to the checkout do nothing, which is the same trap
    pointing the other way. Somebody who just edited a file deserves to be told
    it is not the one in use.
    """
    seed = ROOT / "config" / "home-stack.yml"
    if CONFIG == seed or not seed.is_file() or not CONFIG.is_file():
        return ""
    try:
        a = yaml.safe_load(seed.read_text()) or {}
        b = yaml.safe_load(CONFIG.read_text()) or {}
    except Exception:                                       # noqa: BLE001
        return ""

    def flat(d, prefix=""):
        out = {}
        for k, v in (d or {}).items():
            if isinstance(v, dict):
                out.update(flat(v, f"{prefix}{k}."))
            else:
                out[f"{prefix}{k}"] = v
        return out

    fa, fb = flat(a), flat(b)
    differing = sorted(k for k in set(fa) | set(fb) if fa.get(k) != fb.get(k))
    if not differing:
        return ""
    shown = ", ".join(differing[:6]) + ("..." if len(differing) > 6 else "")
    # Names the live path first and says what to do about it. The old wording
    # led with the checkout's filename, which is the wrong half to put in front
    # of somebody: on 2026-09-01 two separate readers -- one auditing the
    # backups from another repository -- reached a wrong conclusion from the
    # checkout copy and were one step from acting on it. Both had checked
    # carefully; both had checked the file with the obvious name in the obvious
    # place, and neither ran this tool, which is the only thing that was saying
    # otherwise.
    #
    # So it also names the one source of truth that cannot be read wrong: what
    # the container is actually running with. A config file says what somebody
    # intended; only the container says what took effect, and the gap between
    # them is where that afternoon went.
    # `paths.config` is the exception and is called out on its own line. Every
    # other key in the seed is ignored, so a long divergence list is normal and
    # harmless -- but that key is what `_config_path()` reads out of the seed to
    # decide which file is authoritative in the first place. A disagreement
    # there does not mean "the seed is stale", it means the two copies point at
    # different config directories, and whichever one the deployer reaches
    # first wins. Buried among 58 other names, nobody would see it.
    key = "paths.config"
    lede = (f"{CONFIG} is the config in use. config/home-stack.yml in the "
            f"checkout is the seed: the deployer reads `paths.config` out of "
            f"it to find this file, and ignores the rest -- so editing "
            f"anything else there does nothing.\n")
    if key in differing:
        lede += (f"    But {key} DISAGREES between them, and that is the one "
                 f"key the seed is still read for: {fa.get(key)!r} in the "
                 f"checkout against {fb.get(key)!r} deployed.\n")
    return (lede
            + f"    {len(differing)} setting(s) differ: {shown}\n"
            f"    What a service is actually running with is not in either "
            f"file: ask the container.\n"
            f"      docker inspect <container> "
            f"--format '{{{{range .Config.Env}}}}{{{{println .}}}}{{{{end}}}}'")


def _secrets_path() -> Path:
    """The credentials file that is actually authoritative.

    There are two. `secrets/smart-home-bot.env` in the checkout is the seed:
    the deployer copies it to `{paths.config}` on a service's *first* deploy
    and never again, because the admin page owns it after that and re-seeding
    would throw away what somebody set there.

    Which means the deployed copy is the current one, and reading the seed
    instead is how a key set on the admin page never reaches a deploy. That
    happened: a household pasted a working model key into the Credentials
    screen, the page wrote the deployed copy, and `./home-stack deploy` shipped
    the stale one out of the checkout -- so the assistant went on failing with
    the same auth error the key was meant to fix, and both files looked set.

    Prefer the deployed copy when it exists. `HOME_STACK_SECRETS` still wins
    over both, which is what the tests and the admin container set.
    """
    override = os.environ.get("HOME_STACK_SECRETS")
    if override:
        return Path(override)
    seed = ROOT / "secrets" / "smart-home-bot.env"
    try:
        cfg = yaml.safe_load((ROOT / "config" / "home-stack.yml").read_text()) or {}
        live = Path((cfg.get("paths") or {}).get(
            "config", "/var/lib/home-stack/config")) / "smart-home-bot.env"
    except Exception:                                       # noqa: BLE001
        return seed
    return live if live.is_file() else seed


SECRETS = _secrets_path()


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

class Out:
    """Terminal output. Quiet on success, loud and specific on failure."""

    def __init__(self, color: bool = True):
        self.color = color and sys.stdout.isatty()

    def _c(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.color else text

    def step(self, msg: str) -> None:
        print(self._c("36", f"==> {msg}"))

    def sub(self, msg: str) -> None:
        print(f"    {msg}")

    def ok(self, msg: str) -> None:
        print(self._c("32", f"    ok  {msg}"))

    muted = False       # while reading a config that is not this household's

    def warn(self, msg: str) -> None:
        if not self.muted:
            print(self._c("33", f"    warn {msg}"))

    def fail(self, msg: str) -> None:
        # Flushed so the two streams interleave in the order things happened.
        # Piped into a file or the admin page, an unflushed stdout put the
        # summary above the run it summarised.
        sys.stdout.flush()
        print(self._c("31", f"    FAIL {msg}"), file=sys.stderr)
        sys.stderr.flush()


out = Out()


class DeployError(Exception):
    """Anything that should stop this service's deploy and be reported."""


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

class _UniqueKeyLoader(yaml.SafeLoader):
    """YAML that refuses a key written twice in one mapping.

    PyYAML keeps the last one and says nothing; the admin page's parser refuses
    the file. So a config with a repeated key deployed green while the page
    answered 500 (2026-12-22) -- and with two different values, one of them was
    being ignored in silence.
    """

    def construct_mapping(self, node, deep=False):
        seen = {}
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            key = self.construct_object(key_node, deep=True)
            line = key_node.start_mark.line + 1
            if key in seen:
                raise DeployError(
                    f"{shown_path(Path(node.start_mark.name))}: {key!r} is set twice, on lines "
                    f"{seen[key]} and {line}. Keep one of them.")
            seen[key] = line
        return super().construct_mapping(node, deep)


def load_yaml(path: Path) -> dict:
    if not path.exists():
        raise DeployError(
            f"{shown_path(path)} does not exist. "
            f"Copy {path.stem}.example{path.suffix} to it, or run install.sh."
        )
    with path.open() as fh:
        return yaml.load(fh, Loader=_UniqueKeyLoader) or {}


def shown_path(path: Path) -> str:
    """A path as a person would recognise it, wherever it actually is.

    `relative_to` raises when the target is outside the repository, and both
    the config and the secrets file legitimately live elsewhere -- the admin
    container reads them from {paths.config}, and a test points them at a
    scratch directory. A message about a file was aborting on the file's
    location.
    """
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def load_secrets(path: Path) -> dict[str, str]:
    """Parse the env file. Absent keys and empty keys are the same thing here:
    a key present but empty used to reach a container as an empty string, which
    fails as a model outage or a silent 401 rather than as a config error."""
    if not path.exists():
        raise DeployError(
            "secrets/smart-home-bot.env does not exist. "
            "Copy secrets/smart-home-bot.env.example to it and fill it in, "
            "or run: ./home-stack install --generate-secrets"
        )
    if path.stat().st_mode & 0o077:
        out.warn(f"{shown_path(path)} is readable by others; chmod 600 it")

    values: dict[str, str] = {}
    for lineno, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise DeployError(f"secrets/smart-home-bot.env:{lineno}: not KEY=value")
        key, _, val = line.partition("=")
        val = val.strip().strip("'\"")
        if val:
            values[key.strip()] = val
    return apply_secret_aliases(values)


# The portal was called `home-web`, and its credentials were named after it.
# Renaming the service renames the variables; an env file written before that
# still has the old ones, and it is the file a household edited by hand and
# the installer generated. Read the old name when the new one is absent, so an
# upgrade is a pull rather than an editing job.
#
# Old wins nothing: if both are present the new name is used, which is what
# makes this safe to leave in place indefinitely.
SECRET_ALIASES = {
    "HOMECORE_SECRET_KEY": "HOMEWEB_SECRET_KEY",
    "HOMECORE_DEBUG_API_KEY": "HOMEWEB_DEBUG_API_KEY",
    # 2026-09-01: the stack moved off the flat OpenCode Go plan onto Zen, which
    # is the same account and the same key against a different endpoint. The
    # credential did not change, only what it is called -- so an env file that
    # still says OPENCODE_GO_API_KEY keeps working and nobody has to re-paste a
    # key to take the upgrade. The endpoint move is not optional though: see
    # the warning by `assistant.models` in the shipped config.
    #
    # And the new name carries no plan in it, deliberately. One OpenCode key
    # opens both endpoints -- measured, both answer 200 on the same bearer --
    # so naming it after Go or after Zen names the endpoint this stack happens
    # to point at today rather than the thing in the file, which is an account
    # credential. `OPENCODE_ZEN_API_KEY` was the name for part of one
    # afternoon and never reached an env file anywhere, which is why it is not
    # aliased here: an alias for a name nothing ever wrote is a line that can
    # only ever mislead the next person reading this list.
    "OPENCODE_API_KEY": "OPENCODE_GO_API_KEY",
}


def apply_secret_aliases(values: dict[str, str]) -> dict[str, str]:
    """Fill in a renamed secret from the name it used to have."""
    for new, old in SECRET_ALIASES.items():
        if new not in values and old in values:
            values[new] = values[old]
    # The per-member proxy tokens are numbered, so they cannot be listed.
    for key, val in list(values.items()):
        if key.startswith("HOMEWEB_PROXY_TOKEN_"):
            values.setdefault("HOMECORE_PROXY_TOKEN_" + key[len("HOMEWEB_PROXY_TOKEN_"):], val)
    return values


def interpolate(value, cfg: dict):
    """Resolve {services.home-core.port} and friends against the config.

    Dotted names are looked up literally first, so a key containing a dot --
    `services.nanobot-house.gateway_port` -- works without quoting rules.
    """
    if isinstance(value, dict):
        return {k: interpolate(v, cfg) for k, v in value.items()}
    if isinstance(value, list):
        return [interpolate(v, cfg) for v in value]
    if not isinstance(value, str):
        return value

    def resolve(match: re.Match) -> str:
        path = match.group(1)
        node = cfg
        for part in path.split("."):
            if not isinstance(node, dict) or part not in node:
                raise DeployError(
                    f"config has no '{path}' (needed by the manifest)"
                )
            node = node[part]
        return str(node)

    return re.sub(r"\{([a-zA-Z0-9_.-]+)\}", resolve, value)


# How a model in `assistant.models` names the provider it wants. Three, and
# all three can be live at once: the assistant can answer on OpenCode Zen while
# the cameras are read by a model on your own GPU.
# How a model in `assistant.models` names where it runs. A bare name is
# OpenCode Zen; anything else carries its provider as a prefix, so one role can
# run on your own GPU while another goes to a paid API and a third somewhere
# else again -- which is the point of having four of them.
# What never travels into a pushed tree or a staged build context. `.env` and
# `secrets` are the ones that matter: an asset staged into a build context ends
# up in an image layer, and an image is a thing that gets copied around.
TREE_EXCLUDES = (
    ".git", "__pycache__", "*.pyc", ".venv", "node_modules",
    ".env", "secrets", ".pytest_cache", ".mypy_cache",
)


PROGRAMMER_LOCAL_PROVIDER = "programmer_local"

MODEL_PROVIDERS = {
    "ollama": "ollama",              # your own Ollama, on your own hardware
    "ollama-cloud": "ollama_cloud",  # ollama.com
    "openrouter": "openrouter",      # openrouter.ai, one key for many models
    "together": "together_ai",       # together.ai
    "nanogpt": "nanogpt",            # nano-gpt.com, one key for many models
    "openai": "openai",              # OpenAI itself
    # Anthropic's own API (console.anthropic.com), per token. nanobot has the
    # provider built in and speaks the Messages API to it; the key is the same
    # ANTHROPIC_API_KEY opencode reads for the Programmer.
    "anthropic": "anthropic",
    # Anything that speaks the OpenAI API at a URL you give it: a vLLM or
    # llama.cpp server on the LAN, LM Studio, or a provider this package has
    # never heard of. One entry rather than one per vendor, because the only
    # thing that varies is the address -- see cloud.openai_compatible.
    "openai-compatible": "openai_compatible",
    # A second ollama, for vision/OCR. Its own prefix rather than a flag on
    # `ollama:`, because it is a different server: OLLAMA_NUM_PARALLEL and
    # OLLAMA_CONTEXT_LENGTH are server-global, so the only way to give the text
    # roles four small fast slots and an image turn one slot with its own
    # window is to run two and name them apart.
    "ollama-vision": "ollama_vision",
    # The Programmer's local model (`cloud.opencode.fallback`), lent to the
    # Private chat: on this machine, started on demand, waiting its turn for
    # the card like a Programmer turn. Reached through its LAN gate, with the
    # key derived from PROXY_SHARED_SECRET. Private is the only role it takes.
    "programmer-local": PROGRAMMER_LOCAL_PROVIDER,
}


# Which role a sub-agent follows when the household names none of its own.
#
# Module-level rather than a local in apply_model_choices, because the admin
# page shows what a blank field will actually run and must not answer that
# question from a second copy of this map. It already loads this module; a
# blank picker that displayed the wrong inherited model would be worse than
# one that displayed nothing.
# `subagent_powerful` was retired on 2026-09-24: a background task runs on the
# sub-agent model, and hard work somebody waits on is the powerful model's, in
# the chat. A config that still names it is ignored (apply_model_choices).
# The planner and the plan steps (work of several steps in the chat, nanobot's
# tools/plan.py) follow the models they stand in for, the same way.
SUBAGENT_INHERITS = {"subagent": "everyday", "planner": "everyday", "plan_steps": "subagent"}


# Models to fall back to after the household's own choice, in order.
#
# The point is *family*, not quality. On 2026-08-30 the everyday model answered
# 500 on every attempt and the configured fallback answered `Model is disabled`
# in the same minute -- one provider-side change took the rescue out along with
# the thing it was rescuing, and every Alfred in the house said "Internal server
# error" to whoever was typing. A second candidate is only worth having if it
# fails for different reasons than the first.
#
# So: one from each family the gateway routes, cheapest-useful first. Kept here
# rather than in the assistant's config because it is a property of *this
# gateway* -- which models exist and who makes them -- and the deployer is the
# thing that already knows a role from a provider. `./home-stack models` prints
# the live state of every one of these.
#
# Anything unreachable is simply skipped at runtime, so a name going dark costs
# one wasted attempt rather than a broken deploy. Being wrong here is cheap;
# being empty is what was expensive.
# Re-picked for Zen on 2026-09-01. These are bare names, so they have to be
# names *this* gateway routes, and moving off the flat Go plan changed which
# ones those are: `glm-5.3-flash` and `qwen3.8-flash` are on Go's roster and
# not on Zen's, so two thirds of this ladder became a pair of 404s on the end
# of every exhausted retry -- silently, because a fallback is only ever walked
# during an outage nobody is watching.
# None of these three is a shipped role default, and that is the constraint
# that picked them. A name a role already uses is dropped from the chain -- a
# role's own model is not a rescue for that role -- so a ladder built from the
# obvious candidates quietly shrinks: `gpt-5.6-luna` is the shipped `everyday`
# and five other roles, and `deepseek-v4-flash` is the shipped `fallback`, so
# a stock install would get one extra name here, not three. Three families,
# none of them the house's own, is what this was for.
#
# Two of the three went on 2026-09-12, both measured on the house's key:
#   gemini-3.5-flash-lite  Zen serves Gemini only on Google's own shape,
#                          /v1/models/<name>:generateContent (200 there). On
#                          /chat/completions and /responses -- the only two
#                          nanobot speaks -- it is a 500, for every household,
#                          and a 500 reads as transient and gets retried.
#   qwen3.5-plus           401 "Model is disabled" on this account. An account
#                          matter, so it may belong back here for another one.
# What remains is one family after the household's own chain, which is less
# than this was meant to be and more than two dead names at the end of it.
OUTAGE_FALLBACKS = (
    "minimax-m3",             # 512k of context, and a cache price
)


def is_local_provider(provider: str) -> bool:
    """A provider that is a model server on this machine: the household's own
    Ollama or one of its `ollama-<id>` instances (Ollama or llama.cpp), never
    ollama.com -- or the Programmer's local model, lent to it. What the private
    chat may run on."""
    return (provider in ("ollama", PROGRAMMER_LOCAL_PROVIDER)
            or (provider.startswith("ollama_") and provider != "ollama_cloud"))


def split_model(value: str) -> tuple[str, str]:
    """`ollama-cloud:qwen3-vl:8b` -> ("qwen3-vl:8b", "ollama_cloud").

    Split once, on the first colon only: an Ollama model name contains one of
    its own (`qwen3-vl:8b`), and splitting greedily turned the tag into the
    provider and left the model called `qwen3-vl`.
    """
    text = str(value or "").strip()
    prefix, sep, rest = text.partition(":")
    if sep and prefix in MODEL_PROVIDERS and rest:
        return rest, MODEL_PROVIDERS[prefix]
    # `ollama-<id>:` -- any instance in cloud.ollama.instances. By shape, so a
    # model naming a removed instance still splits into its own provider and
    # fails as "not configured" rather than going to Zen as an unknown name.
    local = ollama_instances.provider_of_prefix(prefix) if sep and rest else ""
    if local:
        return rest, local
    return text, "custom"


# Where a hosted provider is reached, and the credential that opens it. The
# same four bases nanobot's config.json carries; written down here as well
# because two consumers outside nanobot -- the portal's chat titler and
# Paperless's AI -- take a plain OpenAI-compatible URL and key from their
# environment and have no provider table of their own.
HOSTED_API_BASE = {
    "custom": ("https://opencode.ai/zen/v1", "OPENCODE_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "together_ai": ("https://api.together.xyz/v1", "TOGETHER_API_KEY"),
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "nanogpt": ("https://nano-gpt.com/api/v1", "NANOGPT_API_KEY"),
}


def ollama_context(cfg: dict, provider: str) -> str:
    """The context window the household's own Ollama behind `provider` serves
    (`cloud.ollama.local.context`, `cloud.ollama.vision.context`), or "" when
    the config does not say.

    The stack does not run those servers, so it cannot know their
    OLLAMA_CONTEXT_LENGTH -- but a consumer that names a window of its own must
    name that one. Ollama reloads a model whose requested context differs from
    the one it holds, so Paperless asking for its default 8192 from a server
    at 65536 would reload the model on every document, and evict whatever the
    assistants had resident.
    """
    iid = ollama_instances.id_of_provider(provider)
    inst = ollama_instances.by_id(cfg).get(iid) if iid else None
    if not inst:
        return ""
    # A legacy entry that never named a window says nothing, rather than the
    # normalizer's default: an invented window reloads the model on every call.
    conf = (cfg.get("cloud") or {}).get("ollama") or {}
    if conf.get("instances") is None:
        legacy = conf.get({"main": "local", "vision": "vision"}.get(iid, ""), {}) or {}
        if not legacy.get("context"):
            return ""
    return str(inst["context"])


def programmer_local_roles(cfg: dict) -> list[str]:
    """The `assistant.models` roles on the Programmer's local model."""
    models = ((cfg.get("assistant") or {}).get("models") or {})
    roles = []
    for role, value in models.items():
        values = value if isinstance(value, list) else [value]
        if any(isinstance(v, str) and split_model(v)[1] == PROGRAMMER_LOCAL_PROVIDER for v in values):
            roles.append(role)
    return roles


def model_endpoint(cfg: dict, secrets: dict, value: str,
                   host_network: bool = False) -> tuple[str, str, str]:
    """`(bare name, OpenAI-compatible base ending in /v1, key)` for a model
    written the way `assistant.models` writes one. `("", "", "")` when blank.

    For the consumers that talk to a provider directly rather than through
    nanobot: they get one URL and one key, so the prefix has to be resolved
    here, against the same tables nanobot's config is built from.

    `host_network` is for home-core, which runs on the host's network: the
    container-facing `host.docker.internal` resolves nowhere there, so the
    local Ollama is handed out at the host's own address (`ollama_host`). A
    vision URL typed with that name means "the host this container runs on",
    and for a host-networked consumer that host is itself -- so it becomes
    loopback, the same answer `_from_this_container()` in admin/app.py gives.
    Rewriting it to the compute host's address instead was right only on a
    one-box install, and pointed the titler at the wrong machine on a split
    one. A provider that is switched off yields an empty URL -- the caller
    falls back rather than exporting an address nothing answers at.
    """
    name, provider = split_model(value)
    if not name:
        return "", "", ""
    endpoints = ollama_endpoints(cfg, secrets)
    url, key = "", ""
    if provider == "ollama":
        url, key = endpoints.get("ollama_host" if host_network else "ollama", ("", ""))
    elif provider == "ollama_cloud" or ollama_instances.is_local_provider(provider):
        url, key = endpoints.get(provider, ("", ""))
        # Another local instance takes no credential. The literal "ollama" is
        # what every other local consumer sends and what its compose default
        # falls back to, so a chosen model and a blank one agree.
        if provider != "ollama_cloud":
            key = "ollama"
        if host_network and url:
            parsed = urlsplit(url)
            if parsed.hostname == "host.docker.internal":
                netloc = "127.0.0.1" + (f":{parsed.port}" if parsed.port else "")
                url = urlunsplit(parsed._replace(netloc=netloc))
    elif provider == "openai_compatible":
        url, key = openai_compatible_endpoint(cfg, secrets)
    elif provider == PROGRAMMER_LOCAL_PROVIDER:
        # Through its LAN gate, which checks the key before starting anything
        # -- the same door the assistants use. Off (`lan: off`), or no shared
        # secret to derive the key from: nothing, and the caller falls back.
        fb = opencode_fallback(cfg)
        shared = (secrets.get("PROXY_SHARED_SECRET") or "").strip()
        if fb and fb.get("lan") != "off" and shared:
            hub = ("127.0.0.1" if host_network
                   else container_address(cfg, "hub", "the Programmer's local model"))
            url = f"http://{hub}:{OPENCODE_FALLBACK_LAN_PORT}/v1"
            key = derive_programmer_local_key(shared)
    elif provider in HOSTED_API_BASE:
        base, secret = HOSTED_API_BASE[provider]
        key = secrets.get(secret, "")
        url = base if key else ""
    if not url:
        return name, "", ""
    url = url.rstrip("/")
    if not url.endswith("/v1"):
        url += "/v1"
    return name, url, key or "ollama"


def container_address(cfg: dict, role: str, setting: str) -> str:
    """The address a bridge-networked container should dial `role` at.

    `from_container` when there is one -- `add_container_addresses` writes
    `host.docker.internal` there for a loopback role -- and the plain address
    otherwise, which is right on a split install where the two agree.

    `.get("address")` rather than `["address"]`: admin/app.py does
    `hosts.setdefault(role, {})` for all three roles and only writes `address`
    when the form field was filled, so a role really can exist with none. A
    KeyError there is a traceback naming a dict key; this names the setting.
    """
    hosts = cfg.get("hosts") or {}
    if role not in hosts:
        raise DeployError(
            f"{setting} is {role!r}, which is not a role under hosts:")
    reach = str((hosts[role] or {}).get("from_container")
                or (hosts[role] or {}).get("address") or "").strip()
    if not reach:
        raise DeployError(
            f"{setting} is {role!r}, and hosts.{role} has no address: to dial")
    return reach


def ollama_instance_url(cfg: dict, inst: dict) -> str:
    """Where a container reaches one local Ollama instance (no trailing /v1)."""
    if inst["url"]:
        return inst["url"]
    if inst.get("legacy_url"):
        # The old vision entry carried its URL outright; kept verbatim so a
        # config nobody has touched deploys exactly as it did.
        return inst["legacy_url"]
    # The container-facing address. The consumers of this URL are containers
    # -- the two assistants, the camera wall's clip reviewer and Paperless's
    # own AI -- and on the default one-PC install the role's `address` is
    # 127.0.0.1, which inside a bridge-networked container is the container
    # itself.
    #
    # One URL for every consumer only works while no consumer is on host
    # networking, where this name resolves nowhere. home-core is exactly that
    # shape and is handed this variable, and is safe only because its compose
    # file does not list it. `loopback_reachability_problems` says so out loud
    # if that changes, and test_deploy.py asserts it over the shipped package
    # -- so it is caught rather than discovered.
    reach = container_address(cfg, inst["host"], f"cloud.ollama.instances[{inst['id']}].host")
    return f"http://{reach}:{inst['port']}"


def _vision_url(cfg: dict, endpoints: dict, local_url: str) -> str:
    vision = str(((cfg.get("assistant") or {}).get("models") or {}).get("vision") or "")
    provider = split_model(vision)[1] if vision else ""
    if ollama_instances.is_local_provider(provider) and provider in endpoints:
        return endpoints[provider][0]
    return endpoints.get("ollama_vision", (local_url, ""))[0]


def ollama_endpoints(cfg: dict, secrets: dict) -> dict[str, tuple[str, str]]:
    """{provider: (base url, api key)} for whichever Ollamas are switched on.

    Both may be. The local one is where a model runs on hardware you own and
    the images never leave the house; the cloud one is ollama.com. A model
    says which it wants, so a house can read its cameras locally and answer
    chat from somewhere else.

    The local key is the literal "ollama" and is never empty on purpose:
    nanobot resolves `${VAR}` in every string in its config and refuses to
    start on an unset reference — the failure is a container that never comes
    up, not a feature that is off.
    """
    conf = (cfg.get("cloud") or {}).get("ollama") or {}

    # `mode: local|cloud` is what this used to be. Translated rather than
    # rejected, so a config written before both could be on at once still
    # deploys.
    if "mode" in conf and "local" not in conf and "cloud" not in conf:
        legacy = str(conf.get("mode", "local")).lower()
        conf = {
            "local": {"enabled": legacy == "local", "host": conf.get("host", "compute"),
                      "port": conf.get("port", 11434)},
            "cloud": {"enabled": legacy == "cloud",
                      "url": conf.get("cloud_url", "https://ollama.com")},
        }

    out_map: dict[str, tuple[str, str]] = {}

    # Every local instance (cloud.ollama.instances, or the old local/vision
    # entries read as that list), under its provider name. The benchmark's is
    # left out: no role runs on it.
    hosts = cfg.get("hosts") or {}
    for inst in ollama_instances.serving(cfg):
        provider = ollama_instances.provider_of(inst["id"])
        out_map[provider] = (ollama_instance_url(cfg, inst), "ollama")
        if provider == "ollama" and not (inst["url"] or inst.get("legacy_url")):
            # The same endpoint as the host sees it. home-core is on host
            # networking, where `host.docker.internal` does not resolve at all.
            # Two names because there are two right answers, exactly as with
            # `address` and `from_container`.
            out_map["ollama_host"] = (
                f"http://{hosts[inst['host']]['address']}:{inst['port']}", "ollama")

    # ollama.com is on when its key is set, and off when it is not. There is no
    # `enabled:` to agree with: a switch beside a credential is two things to
    # get wrong, and the pair used to disagree in the expensive direction --
    # `enabled: true` with an empty key was a hard deploy failure over a
    # provider nobody was using. Same rule as openrouter, together and openai.
    cloud = conf.get("cloud") or {}
    key = secrets.get("OLLAMA_API_KEY", "")
    if key:
        out_map["ollama_cloud"] = (
            str(cloud.get("url") or "https://ollama.com").rstrip("/"), key)

    return out_map


def docker_socket_gid() -> str:
    """The group that owns /var/run/docker.sock, as a number.

    The admin container drops to the deploying user and would otherwise lose
    the socket with it. Read off the socket rather than assumed: the docker
    group's gid differs between distributions, and a wrong number is a
    container that starts fine and cannot deploy anything.
    """
    try:
        return str(os.stat("/var/run/docker.sock").st_gid)
    except OSError:
        # No socket here -- a remote-only deploy, or a machine that has not
        # installed docker yet. `0` is honest: it grants nothing extra.
        return "0"


def host_addresses(cfg: dict, role: str = "hub") -> list[str]:
    """Every address a browser might use to reach `role`.

    What this exists for is `browsable_address()` below, which picks the one a
    dashboard tile should link to. It has to contain what a person actually
    types, and what a person types is usually neither `localhost` nor
    127.0.0.1 -- it is the machine's address on the LAN, from a phone.

    `hosts.<role>.address` is 127.0.0.1 on a single-box install, so it cannot
    be the whole answer. When the role is this machine the real interfaces are
    enumerated; when it is somewhere else the configured address is what there
    is, and is right.
    """
    hosts = cfg.get("hosts") or {}
    configured = (hosts.get(role) or {}).get("address", "127.0.0.1")
    found = ["localhost", "127.0.0.1", configured]
    if configured in _LOOPBACK:
        # Only for a local role. Reading this machine's interfaces to answer a
        # question about another machine would be worse than not answering.
        try:
            # `ip addr`, not `hostname -I`: the latter returns every address on
            # the box including bridge gateways nothing reaches it by -- it
            # offered 192.168.0.1 here, which is not an interface anybody can
            # use. Filtering by interface name is what keeps docker's own
            # networks out.
            out_ = subprocess.run(
                ["ip", "-4", "-o", "addr", "show", "scope", "global"],
                capture_output=True, text=True, timeout=5)
            for line in out_.stdout.splitlines():
                parts = line.split()
                if len(parts) < 4:
                    continue
                iface, cidr = parts[1], parts[3]
                if iface.startswith(("docker", "br-", "veth", "virbr")):
                    continue
                found.append(cidr.split("/")[0])
        except (OSError, subprocess.SubprocessError):
            pass
        if not any(a not in _LOOPBACK and a != "localhost" for a in found):
            # No `ip` binary. The admin image has none, and this function is
            # what decides the address in every dashboard tile, every ntfy
            # link and every `{derived.*_self_url}` -- so a deploy from that
            # page wrote 127.0.0.1 into all of them, which opens the *phone*.
            #
            # A datagram socket "connected" to a documentation address sends
            # nothing and never leaves the machine; it just asks the kernel
            # which local address it would route from. No binary, no
            # dependency, and it answers the question the `ip` parse above was
            # approximating.
            try:
                probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    probe.settimeout(1)
                    probe.connect(("192.0.2.1", 9))  # TEST-NET-1, RFC 5737
                    found.append(probe.getsockname()[0])
                finally:
                    probe.close()
            except OSError:
                pass
    seen, keep = set(), []
    for a in found:
        a = a.strip()
        if not a or a in seen:
            continue
        seen.add(a)
        keep.append(a)
    return keep


def browsable_address(cfg: dict, role: str = "hub") -> str:
    """The address a browser on somebody's phone can actually open.

    `hosts.<role>.address` is 127.0.0.1 on a single-box install, and a link
    to 127.0.0.1 opens the *phone*. Every tile on the household dashboard was
    built from it, so every one of them was a dead link from anything but the
    hub itself -- which is the one device nobody browses from.

    The `dns:` name is not used, deliberately. Those are the names people type
    and they only work where something answers them: `house.home` does not
    resolve on this network while `cameras.home` does, so half the tiles would
    work and half would not, for a reason nothing on the page could explain. An
    address on the LAN needs no DNS at all.
    """
    for candidate in host_addresses(cfg, role):
        if candidate not in _LOOPBACK and candidate != "localhost":
            return candidate
    return (cfg.get("hosts") or {}).get(role, {}).get("address", "127.0.0.1")


def member_notification_topics(cfg: dict) -> dict[str, str]:
    """`NTFY_TOPIC_<MEMBER>` for anyone whose topic is not their member id.

    The portal derives a member's ntfy topic from their folder name --
    `user1` becomes `User1` -- and lets `NTFY_TOPIC_<FOLDER>` override it.
    Nothing supplied that variable, so a household that already had ntfy
    published to topics named after the ids this package generates, while every
    phone in the house was subscribed to the names people use. The
    notifications went out and nobody got them.

    So a member may carry `ntfy_topic:`. Absent, it falls back to the display
    name, which is what an existing install almost always used -- the old
    portal derived the topic from a folder named after the person.
    """
    out_map = {}
    for member in cfg.get("members") or []:
        mid = str(member.get("id") or "").strip()
        if not mid:
            continue
        topic = str(member.get("ntfy_topic")
                    or member.get("display_name") or "").strip()
        if not topic or topic.capitalize() == mid.capitalize():
            continue
        out_map[f"NTFY_TOPIC_{mid.upper()}"] = topic
    return out_map


def share_folder(member: dict) -> str:
    """The folder on the share this person's files live in.

    What the house calls somebody, which is their first name and not the
    `user4` this package generates for them. An install carried across from an
    older setup already has those folders on the share with years of files in
    them, and the portal finds them by this name and no other.

    `folder:` wins, and exists so that renaming somebody on the admin page
    cannot move their files: display names are edited, folders are not.
    Without one, the display name is slugified -- accents folded, spaces
    dropped -- which is what those older setups used and what a fresh install
    would want anyway.
    """
    mid = str(member.get("id") or "").strip()
    explicit = str(member.get("folder") or "").strip()
    if explicit:
        return explicit
    name = unicodedata.normalize("NFKD", str(member.get("display_name") or ""))
    slug = "".join(c for c in name.lower()
                   if c.isascii() and (c.isalnum() or c in "-_"))
    return slug or mid


def portal_logins(cfg: dict) -> dict:
    """`{member id: login id}` from the portal's user store.

    People sign in with a login id that is not their member id -- the store is
    the only thing that knows which is which. Read rather than derived, and
    tolerant of not being there: on a machine that has not deployed the portal
    yet there is no store, and a service whose authorisation table comes out
    empty refuses everybody, which is the right way for one to fail.
    """
    # `.get`, because this is called from `derive()` -- which runs before a
    # config has necessarily been filled in, and a suite's fixture config has
    # no `paths:` at all. No store is the same answer as an unreadable one.
    state = (base_paths(cfg) or {}).get("state")
    if not state:
        return {}
    path = Path(state) / "home-core" / "users.json"
    try:
        users = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for user in users if isinstance(users, list) else []:
        member = str(user.get("member") or "").strip()
        login = str(user.get("username") or "").strip()
        if member and login:
            out[member] = login
    return out


def member_locales(cfg: dict) -> str:
    """`"<login id>:<locale>,..."` -- who reads the portal in what language.

    Keyed on the login, because this is read from a request: the session
    carries that id and nothing else. `members[].locale` is the setting the
    admin page already writes and the deployer already uses for the assistant's
    own profiles; the portal never received it at all, so every member got the
    house default and `_pick_locale`'s promise of "then the member's saved
    preference" had nothing to consult.

    A member with no locale is left out rather than defaulted here -- the portal
    already falls back to the house language, and saying `es` twice is not the
    same as saying nothing.
    """
    logins = portal_logins(cfg)
    pairs = []
    for member in (cfg.get("members") or []):
        mid = str(member.get("id") or "").strip()
        locale = str(member.get("locale") or "").strip()
        login = logins.get(mid)
        if login and locale:
            pairs.append(f"{login}:{locale}")
    return ",".join(pairs)


def member_people(cfg: dict) -> str:
    """`"<login id>:<a|m>:<name>,..."` -- who each login is, for a service that
    shows people (home-devices puts the phones on the floor plan) and must
    show only an admin everyone. `a` is an admin, `m` a member. Keyed on the
    login for the same reason as member_locales(); an inactive member is left
    out, and so is anyone without a login. `,` and `:` in a name become
    spaces, so the value always splits.
    """
    logins = portal_logins(cfg)
    pairs = []
    for member in (cfg.get("members") or []):
        mid = str(member.get("id") or "").strip()
        login = logins.get(mid)
        if not login or member.get("active") is False:
            continue
        name = re.sub(r"[,:]", " ", str(member.get("display_name") or mid)).strip() or mid
        pairs.append(f"{login}:{'a' if member.get('admin') else 'm'}:{name}")
    return ",".join(pairs)


# Tesseract's name for each locale this stack ships -- only for the ones the
# paperless-ngx image carries, which bundles deu, eng, fra, ita and spa. zh and
# ja are left out rather than named: a language the image lacks fails every
# consumption, and installing one (PAPERLESS_OCR_LANGUAGES) is not wired here.
_OCR_LANGUAGES = {"en": "eng", "es": "spa", "fr": "fra", "it": "ita", "de": "deu"}


def ocr_language(cfg: dict) -> str:
    """Paperless's OCR languages, `+`-joined: the house language first, then
    each member's, then English.

    It was `eng`, in the compose file, for a house whose documents are mostly
    Spanish -- and the Spanish data was in the image the whole time. Tesseract
    reads the first language as the main one, so the order is the setting's
    order; English goes last because it is in most paperwork anyway.
    """
    locales = [(cfg.get("locale") or {}).get("default")]
    locales += [m.get("locale") for m in (cfg.get("members") or [])]
    out = []
    for loc in locales + ["en"]:
        code = _OCR_LANGUAGES.get(str(loc or "").strip().lower().replace("_", "-").split("-")[0])
        if code and code not in out:
            out.append(code)
    return "+".join(out)


def member_logins(cfg: dict) -> str:
    """`"<login id>:<folder>,..."` -- the join a service is given when a token
    proves a login and the thing it may touch is a folder.

    People sign in with an id that is not their member id, and only the portal's
    user store knows which is which. A member with no portal account is simply
    absent: there is no request they could make.
    """
    logins = portal_logins(cfg)
    by_id = {str(m.get("id") or "").strip(): m for m in (cfg.get("members") or [])}
    pairs = []
    for mid in member_ids(cfg):
        login, member = logins.get(mid), by_id.get(mid)
        if login and member is not None:
            pairs.append(f"{login}:{share_folder(member)}")
    return ",".join(pairs)


def admin_logins(cfg: dict) -> str:
    """The login ids of the members `members[].admin` marks as parents.

    Exported rather than left to a service's own default, because a default is
    a list of people any copy of that service would let in.
    """
    logins = portal_logins(cfg)
    by_id = {str(m.get("id") or "").strip(): m for m in (cfg.get("members") or [])}
    return ",".join(logins[mid] for mid in member_ids(cfg)
                    if logins.get(mid) and (by_id.get(mid) or {}).get("admin"))


def member_share_folders(cfg: dict) -> str:
    """`user1:ana,user2:bo` -- the map the portal keys its share access on."""
    return ",".join(
        f"{m['id']}:{share_folder(m)}" for m in (cfg.get("members") or [])
        if str(m.get("id") or "").strip())


def notification_urls(cfg: dict) -> tuple[str, str]:
    """(as the host dials it, as a container dials it) for notifications.

    `cloud.notifications.mode` decides which ntfy the house publishes to:

      local     the container this stack deploys on the hub
      external  one you host elsewhere, at `external_url`
      off       none, and every consumer gets an empty string

    This was hardcoded to the local container in all three places that export
    NTFY_BASE_URL, so `mode: external` was a setting the config accepted, the
    service description advertised, and nothing ever read -- the portal went on
    publishing to the local address while the household's real ntfy sat
    unreferenced. A setting that never reaches a container is worse than one
    nobody changed.

    Two values because they differ only in the local case, where the host says
    127.0.0.1 and a bridge-networked container has to say something else. An
    external URL is a name both can resolve, so it is returned twice.
    """
    conf = (cfg.get("cloud") or {}).get("notifications") or {}
    mode = str(conf.get("mode", "local")).lower()
    if mode == "off":
        return "", ""
    if mode == "external":
        url = str(conf.get("external_url") or "").strip().rstrip("/")
        # A person types a hostname, and a hostname is not a URL: without a
        # scheme this reaches the containers as `ntfy.example.com` and every
        # publish fails on it. https, not http -- an ntfy somewhere else is
        # reached over the internet, and quietly picking the plaintext one
        # would put the household's notifications on the wire in clear.
        if url and "://" not in url:
            url = f"https://{url}"
        if not url:
            raise DeployError(
                "cloud.notifications.mode is 'external' but external_url is "
                "empty.\n    Give it the address of your ntfy, or switch the "
                "mode back to 'local'.")
        return url, url
    hosts = cfg.get("hosts") or {}
    hub = hosts.get("hub") or {}
    port = ((cfg.get("services") or {}).get("ntfy") or {}).get("port", 21031)
    return (f"http://{hub.get('address', '127.0.0.1')}:{port}",
            f"http://{hub.get('from_container') or hub.get('address', '127.0.0.1')}:{port}")


def openai_compatible_endpoint(cfg: dict, secrets: dict) -> tuple[str, str]:
    """(base url, api key) for `cloud.openai_compatible`, or ("", "").

    One provider entry rather than one per vendor. Everything in this class --
    vLLM, llama.cpp's server, LM Studio, LocalAI, and most hosted APIs that are
    not OpenAI -- differs only in its address, so what a household configures
    is an address and a key.

    The URL is normalised to end without `/v1`. People paste both forms from a
    provider's own documentation, and nanobot appends the path itself: the
    doubled `/v1/v1/chat/completions` that produces is a 404 on every turn,
    which is exactly the NANOBOT_URL failure this package already has a test
    for. Stated here rather than left to whoever writes the config.
    """
    conf = (cfg.get("cloud") or {}).get("openai_compatible") or {}
    if not conf.get("enabled"):
        return "", ""
    url = str(conf.get("url") or "").strip().rstrip("/")
    if not url:
        raise DeployError(
            "cloud.openai_compatible.enabled is true but its url is empty.\n"
            "    Give it the server's base address, or switch it off.")
    if url.endswith("/v1"):
        url = url[:-3]
    key = secrets.get("OPENAI_COMPATIBLE_API_KEY", "")
    # No refusal on an empty key: plenty of servers in this class take none at
    # all -- a llama.cpp or vLLM instance on the LAN is the ordinary case --
    # and demanding one would make the common setup impossible to express.
    return url, key


# What makes each provider usable, in the words somebody would need to fix it.
# `custom` is the bare-name case -- OpenCode Zen -- whose key is required for
# the whole unit, so it is never the thing that is missing here.
PROVIDER_REQUIREMENT = {
    "ollama": "cloud.ollama.local.enabled",
    "ollama_cloud": "the OLLAMA_API_KEY credential",
    "openrouter": "the OPENROUTER_API_KEY credential",
    "together_ai": "the TOGETHER_API_KEY credential",
    "nanogpt": "the NANOGPT_API_KEY credential",
    "openai": "the OPENAI_API_KEY credential",
    "anthropic": "the ANTHROPIC_API_KEY credential",
    "openai_compatible": "cloud.openai_compatible",
    "ollama_vision": "cloud.ollama.vision",
    PROGRAMMER_LOCAL_PROVIDER: "cloud.opencode.fallback (the Programmer's local model)",
}



def alias_alfred_mcp_port(cfg: dict) -> None:
    """`services.alfred-mcp.port` was what `port_base` is now. Read it.

    The bridge used to be one container on one `port:`; it is now one per
    member counting up from `port_base:`. A config written before that carries
    only the old name, and two things go wrong without this: the manifest's
    `{services.alfred-mcp.port_base}` hard-fails `interpolate` -- "config has
    no ...", on a service that was deploying yesterday -- and a household that
    had moved the port off 21071 gets the shipped default back silently,
    because the renderer's own fallback is a constant rather than their
    setting.

    Written into the config rather than read at each use, because the manifest
    interpolates the key literally and cannot be given a fallback. Old names
    for config keys are aliased on read here, as everywhere else.
    """
    conf = (cfg.get("services") or {}).get("alfred-mcp")
    if isinstance(conf, dict) and "port_base" not in conf and "port" in conf:
        conf["port_base"] = conf["port"]


def opencode_port_base(cfg: dict) -> int:
    """The first member's `opencode serve` port; the rest count up from it.

    A base rather than a URL, because this stack now *runs* these -- one
    systemd user unit per member -- where it used to be pointed at a single one
    somebody else had started. The same arithmetic the assistants use, and for
    the same reason: a port derived from a member's position cannot be right
    for one member and wrong for the next.
    """
    conf = (cfg.get("cloud") or {}).get("opencode") or {}
    return int(conf.get("port_base", 4096))


def opencode_servers(cfg: dict) -> dict[str, str]:
    """`{member: url}` for every member with an opencode of their own, or {}.

    Empty when `cloud.opencode` is off, and empty is the whole switch: the
    Programmer falls back to the nanobot Alfred for everybody. Falling back is
    right rather than a half-working feature, because the two backends do the
    same job.

    Loopback addresses, and correct as such: the only consumer is HomeCore,
    which runs `network_mode: host` and therefore shares this namespace.
    `host.docker.internal` -- right for every bridge-networked consumer in the
    manifest -- resolves nowhere there. It is also what lets anything reach an
    opencode bound to loopback, which is the whole boundary in front of an
    agent that has a shell.
    """
    conf = (cfg.get("cloud") or {}).get("opencode") or {}
    if not conf.get("enabled"):
        return {}
    members = _generator(GENERATORS["alfred-mcp"]).members(cfg)
    if not members:
        # Said, not refused. A household upgrading into this has nobody ticked
        # yet, and failing the deploy would stop *everything* over one
        # profession that has a working fallback -- the assistant's Programmer,
        # which is what they had before this existed. So: switched on with
        # nobody to serve behaves exactly as switched off, and says so.
        out.warn("cloud.opencode is on but nobody has the Programmer switched "
                 "on, so no opencode is configured. Tick it on somebody's page "
                 "in the admin; until then their Programmer runs on the "
                 "assistant.")
        return {}
    base = opencode_port_base(cfg)
    return {m: f"http://127.0.0.1:{base + i}" for i, m in enumerate(members)}


# The credentials opencode is handed, when the household has them. Named rather
# than swept from the secrets file: this decides what the Programmer can spend,
# and a rule like "anything ending in _API_KEY" would quietly hand it the
# camera's, the document store's and the notification service's as well.
#
# OPENCODE_API_KEY is deliberately absent. opencode holds its own OpenCode
# credential in auth.json, put there by `opencode auth login`, and that is the
# one it uses for Zen and Go -- this stack has never read it and should not
# start now.
OPENCODE_PROVIDER_KEYS = (
    "TOGETHER_API_KEY",
    "OPENROUTER_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "OLLAMA_API_KEY",
)


def opencode_api(cfg: dict) -> str:
    """Which opencode is installed: `v1` (OpenCode 1, 1.18.x) or `v2`
    (OpenCode 2, 2.x).

    Two programs behind one binary name, and they share no routes: v1 serves
    `/session` and a directory-scoped `/event`; v2 serves `/api/*`, requires a
    password, and hands MCP tools to the model through one `execute` tool.
    Installing OpenCode 2 over 1 changes which this must say, and nothing else
    tells -- `_opencode_version_mismatch` asks the binary the unit starts, and
    the deploy says so when the two disagree.

    (Before 2026-10-28 `v2` named the `/api/*` routes on the OpenCode 1
    binary, an experimental surface that never mounted MCP tools. Nothing
    here drives that any more.)

    Refused rather than defaulted when it is neither: a typo would quietly mean
    v1, and the household would be told nothing while wondering why the
    Programmer answers as the assistant.
    """
    given = ((cfg.get("cloud") or {}).get("opencode") or {}).get("api")
    # Absent means v1; anything *written* is read as written. `or "v1"` would
    # have swallowed the ones worth refusing -- YAML reads a bare `no` as the
    # boolean false, and a household that typed something has said something.
    raw = "v1" if given is None else str(given).strip().lower()
    if raw not in ("v1", "v2"):
        raise DeployError(
            f"cloud.opencode.api is {raw!r}; it must be v1 or v2.\n"
            f"    v1 is OpenCode 1 (1.18.x), v2 is OpenCode 2 (2.x) -- "
            f"whichever `opencode --version` says is installed.")
    return raw


def _opencode_version_mismatch(target, member: str, cfg: dict) -> str:
    """Why the installed opencode is not the one `cloud.opencode.api` names,
    or "" when it is -- or when there is no way to tell.

    OpenCode 2 installs over OpenCode 1 under the same name, and nothing else
    notices: the unit crash-loops or serves routes the portal does not call,
    and the Programmer quietly answers on the assistant. It did for four days
    (2026-10-24 to 10-28). The binary asked is the one the unit actually
    starts -- `OPENCODE_BIN` as systemd resolves it, drop-ins included -- not
    whatever `opencode` the shell finds.
    """
    shown = target.run(
        f"systemctl --user show -p Environment opencode-serve@{shlex.quote(member)}",
        capture=True, check=False)
    env_line = getattr(shown, "stdout", "") or ""
    m = re.search(r"(?:^|\s)OPENCODE_BIN=(\S+)", env_line)
    if not m:
        return ""
    ver = target.run(f"{shlex.quote(m.group(1))} --version 2>/dev/null",
                     capture=True, check=False)
    found = re.search(r"(\d+)\.\d+\.\d+", getattr(ver, "stdout", "") or "")
    if not found:
        return ""
    major = int(found.group(1))
    want = opencode_api(cfg)
    if (want == "v1") == (major == 1):
        return ""
    return (f"{m.group(1)} is OpenCode {found.group(0)}, but cloud.opencode.api "
            f"is {want}. Set cloud.opencode.api to "
            f"{'v2' if major >= 2 else 'v1'} and deploy again, or point the "
            f"unit's OPENCODE_BIN at an OpenCode {'1' if want == 'v1' else '2'} "
            f"build.")


def _opencode_restart_remedy(target) -> str:
    """What to actually do about an opencode-serve that would not restart.

    Two different failures wore one message. A household that has never run
    `install --opencode` has no units, and installing them is the answer. But a
    deploy launched from the **admin page** runs inside the admin container,
    which has no systemd at all -- there is not even a `systemctl` binary in
    that image -- so it can never restart a host process, however many times
    somebody installs the units. Telling that household to install them sends
    them round a loop, which is worse than saying nothing.

    So ask which it is, and answer that one.
    """
    have = target.run("command -v systemctl >/dev/null 2>&1", check=False)
    if getattr(have, "returncode", 1) != 0:
        return ("This deploy cannot reach systemd -- which is what a deploy "
                "launched from the admin page does, the container having none. "
                "The files are written; run `./home-stack deploy alfred-mcp` "
                "from a shell on this machine to restart it.")
    return "Run ./home-stack install --opencode to install the units."


# Which models the Programmer may use, and where each runs. `primary` takes a
# turn first, `secondary` takes it when the primary fails (its provider is out,
# its credit is gone). An entry is `local` -- the house's own model, on omp --
# or `<provider>/<model>` for one of three cloud providers:
#
#   opencode-go/..  OpenCode Go    flat plan        runs on opencode serve
#   opencode/..     OpenCode Zen   per token        runs on opencode serve
#   anthropic/..    Anthropic      per token/credit runs on omp (omp-serve)
#
# Only opencode serve runs opencode's providers, and nothing else falls back to
# it: a local or Anthropic turn whose omp is down is an error, not an opencode
# turn. One cloud model and one local model is what the portal's two engines
# can hold, so two cloud entries are refused here rather than half-working.
PROGRAMMER_CLOUD_PROVIDERS = ("opencode-go", "opencode", "anthropic", "openai")
# An Anthropic model is the one cloud shape omp runs without a provider block,
# and omp-serve takes it per turn; the entry check and omp_cloud_model share
# this so a name that passes one cannot be dropped by the other.
OMP_CLOUD_MODEL_RE = re.compile(r"(?:anthropic|openai)/[A-Za-z0-9._-]{1,64}")
PROGRAMMER_ENTRY_RE = re.compile(r"(opencode-go|opencode)/[A-Za-z0-9._:/@-]{1,120}|"
                                 + OMP_CLOUD_MODEL_RE.pattern)


def programmer_models(cfg: dict) -> dict:
    """`cloud.opencode.primary` and `.secondary`, checked; {} when neither is set
    (the older `model` + `fallback.first` pair is then what applies).

    -> {"primary", "secondary", "cloud": the cloud entry or "", "local": bool,
        "first": primary is local}
    """
    conf = (cfg.get("cloud") or {}).get("opencode") or {}
    primary = str(conf.get("primary") or "").strip()
    secondary = str(conf.get("secondary") or "").strip()
    if secondary.lower() in ("none", "off"):
        secondary = ""
    if not primary and not secondary:
        return {}
    for name, value in (("primary", primary), ("secondary", secondary)):
        if value and value != "local" and not PROGRAMMER_ENTRY_RE.fullmatch(value):
            raise SystemExit(
                f"cloud.opencode.{name} is {value!r}: `local`, or <provider>/<model> with the "
                f"provider one of {', '.join(PROGRAMMER_CLOUD_PROVIDERS)}")
    if not primary:
        raise SystemExit("cloud.opencode.secondary is set without a primary")
    entries = [e for e in (primary, secondary) if e]
    if len(entries) == 2 and entries[0] == entries[1]:
        raise SystemExit("cloud.opencode.primary and .secondary are the same model")
    clouds = [e for e in entries if e != "local"]
    if len(clouds) > 1:
        raise SystemExit("cloud.opencode.primary and .secondary are both cloud models: the "
                         "Programmer runs one cloud model and the house's own model, in either "
                         "order")
    local = "local" in entries
    fb = conf.get("fallback")
    if (local or any(OMP_CLOUD_MODEL_RE.fullmatch(c) for c in clouds)) and not (isinstance(fb, dict) and fb.get("model")):
        raise SystemExit("cloud.opencode.primary/secondary need cloud.opencode.fallback.model: "
                         "the local model's settings, which omp-serve is also built from")
    return {"primary": primary, "secondary": secondary, "cloud": clouds[0] if clouds else "",
            "local": local, "first": primary == "local"}


def omp_cloud_model(cfg: dict) -> str:
    """The Programmer's cloud model when it runs on omp, else "".

    Go was cancelled on 2026-12-10 and the Programmer moved to Anthropic; with
    the harness set to omp, its cloud turns run there too (omp-serve takes the
    model per turn). Only Anthropic's and OpenAI's own: omp knows both without
    a provider block, so nothing else has to be rendered for them. Any other model stays on opencode.
    """
    fb = opencode_fallback(cfg)
    model = opencode_model(cfg)
    if fb and fb.get("harness") == "omp" and OMP_CLOUD_MODEL_RE.fullmatch(model):
        return model
    return ""


# The models the settings page switches a role between, and the roles it does
# (docs/chatgpt.md). Both makers' own APIs, which every assistant's config
# declares, so nothing has to be deployed for one to answer.
SWITCH_MODELS = (("anthropic", "claude-haiku-5-5"), ("anthropic", "claude-sonnet-5-6"),
                 ("anthropic", "claude-opus-5-6"), ("openai", "gpt-6-luna"), ("openai", "gpt-6.1-terra"),
                 ("openai", "gpt-6.2-sol"), ("openai", "gpt-6.3-astra"))
LIVE_PROVIDERS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
LIVE_MODELS_FILE = "live-models.json"


def switch_roles() -> tuple[str, ...]:
    return ("everyday", "powerful", *KNOWN_PROFESSIONS)


def live_models(cfg: dict) -> dict[str, dict[str, str]]:
    """What a role runs on, for the assistants and the portal to read while
    they run: {role: {model, provider}}, and `programmer_omp`, the model the
    Programmer's cloud turns ask omp for. Written by the settings page on every
    save and by each deploy, from the same settings.

    Only roles on LIVE_PROVIDERS: any other provider may be one a running
    assistant has no address for. Not a role that rotates between two models."""
    assistant = cfg.get("assistant") or {}
    models = assistant.get("models") or {}
    out = {}
    for role in switch_roles():
        value = models.get(role)
        if not isinstance(value, str) or role in (assistant.get("rotation") or {}):
            continue
        name, provider = split_model(value)
        if provider in LIVE_PROVIDERS:
            out[role] = {"model": name, "provider": provider}
    # omp takes only the models it was started with (omp_cloud_env); any other
    # waits for the deploy that names it.
    omp = omp_cloud_model(cfg)
    if tuple(omp.split("/", 1)) in SWITCH_MODELS:
        out["programmer_omp"] = {"model": omp, "provider": omp.split("/", 1)[0]}
    return out


def programmer_omp_only(cfg: dict) -> bool:
    """True when `primary`/`secondary` are set: opencode serve then runs
    opencode's own providers and nothing else, so a turn that belongs on omp is
    never quietly handed to it when omp-serve is down."""
    return bool(programmer_models(cfg))


def opencode_serve_needed(cfg: dict) -> bool:
    """True when some Programmer turn can land on `opencode serve`.

    Only OpenCode's own providers run there now: Go and Zen. Anthropic and the
    local model run on omp (`programmer_omp_only`), and with nothing routed to
    it an `opencode serve` per member is an agent with a shell and every
    provider credential, idling for nobody (household decision, 2026-12-15).
    The older `model` + `fallback` shape keeps opencode unless its cloud model
    is one omp takes (`omp_cloud_model`)."""
    models = programmer_models(cfg)
    if models:
        return models["cloud"].startswith(("opencode-go/", "opencode/"))
    return not omp_cloud_model(cfg)


def opencode_model(cfg: dict) -> str:
    """Which model opencode should answer the Programmer with, or "".

    `"<providerID>/<modelID>"`, written into the agent's own front matter --
    opencode's native way of pinning a model to an agent -- rather than passed
    on every request. Nothing in this stack calls it: opencode owns the
    provider, the credential and the routing, and this only says which one.

    It is deliberately **not** a role in `assistant.models`. That list is the
    roster of models *nanobot* calls, and every entry in it is something this
    deployer can build a provider for. An `opencode:` entry there was a
    category error, and it showed: it needed a prefix in MODEL_PROVIDERS, an
    exception in apply_model_choices so the profession's fallback would not be
    handed a provider nanobot cannot build, and a check to refuse the prefix on
    every other role. One setting in the block that already configures opencode
    costs none of that.

    Empty means opencode decides. On an account with OpenCode Zen that is a
    *free* model -- `big-pickle` at the time of writing -- and the free tier's
    own documentation says collected data may be used to improve the model.
    What the Programmer reads is this house's code, so a household that cares
    about that names one here rather than leaving it.
    """
    pm = programmer_models(cfg)
    if pm:
        return pm["cloud"]
    conf = (cfg.get("cloud") or {}).get("opencode") or {}
    return str(conf.get("model") or "").strip()


# The Programmer's local model when OpenCode Go is out (2026-09-30: the weekly
# limit left the Programmer with nothing for four days). opencode reaches it as
# the `home` provider at a loopback socket; the socket starts it on the Studio's
# card, pausing the Studio first, and stops it when idle
# (deploy/host/programmer-local.*). Ports fixed, as the socket unit spells them.
OPENCODE_FALLBACK_PROVIDER = "home"
OPENCODE_FALLBACK_PORT = 11460
OPENCODE_FALLBACK_BACKEND = 11461
# Where the model answers the LAN. A port of its own, and `lan` decides what
# it does: "off" (loopback, only while reserved), "reserved" (every address,
# only while somebody reserved the card for coding from the admin page) or
# "demand" (every address, always: the first request reserves the Studio's
# card and loads the model, like the loopback socket above, and fifteen quiet
# minutes give it back). In "demand" the key is checked *before* the model is
# started (programmer-local-lan-gate.py): a scan or a request without it gets
# a 401 and the Studio keeps its card. Anything holding the key can still
# take the card whenever it likes, which is why the household has to ask.
OPENCODE_FALLBACK_LAN_PORT = 11462
OPENCODE_FALLBACK_LAN_MODES = ("off", "reserved", "demand")
# The two engines that can serve it. Strata is a container with its own
# engines, for the files only it runs: the GGUFs of Qwen3.8-Flash-Next and the
# `.strata` packs (Inkling 2 Mini). Pinned, because the tag is what was
# measured here: 5/5 on the coding problems through pi on 2026-12-03, the Coder
# GGUF in 18 min on 0.2.24 against 35 on 0.2.13, and Inkling 2 Mini SQ-10 in
# 5 min, the whole model on one 12 GB card.
OPENCODE_FALLBACK_ENGINES = ("llamacpp", "strata")
OPENCODE_STRATA_FILES = (".gguf", ".strata")
STRATA_IMAGE = "ghcr.io/niko1221/strata:0.2.24-cuda13"
# `cloud.opencode.fallback.strata` picks one of the measured pins: 0.2.24 for
# the Coder, 0.2.28 for Qwen4 (the house bench, 26/28 on 2026-12-07). `kv` and
# `strata_set` are the engine settings that bench ran with (int8 KV for a 256k
# window on 12 GB, the prompt-cache spacing in EVERYDAY_LOCAL_STRATA_SET).
# 0.2.29 (2026-12-08) is the first that knows ISTA-DASLab's GSQ-RCO builds of
# Qwen4 (build `GSQ-RCO-IQ3_XXS`, its Q8_0 table as shard 2). Not on the house
# bench yet: it is here so the Programmer can run them, and nothing else moves.
# 0.2.32 (2026-12-15) adds ISTA-DASLab's four K-quant GSQ-RCO builds (build
# `GSQ-RCO-Q3_K_XXS` and the rest, the same Q8_0 table as shard 2) and
# `STRATA_PCIE_FAST_LINK`. Not on the house bench yet: it is here so they can be
# measured against IQ3_XXS, and nothing else moves.
OPENCODE_STRATA_DRAFTING = ("", "auto", "mtp", "dflash2", "off")
OPENCODE_STRATA_IMAGES = {"0.2.24": STRATA_IMAGE,
                          "0.2.28": "ghcr.io/niko1221/strata:0.2.28-cuda13",
                          "0.2.29": "ghcr.io/niko1221/strata:0.2.29-cuda13",
                          "0.2.32": "ghcr.io/niko1221/strata:0.2.32-cuda13"}
OPENCODE_STRATA_KV = ("", "int8")
# The env var opencode reads the local model's key from ({env:...} in its
# config), so the config itself stays free of credentials.
OPENCODE_FALLBACK_KEY_ENV = "PROGRAMMER_LOCAL_API_KEY"
# Which harness runs the local model's turns. `opencode` by default; `omp`
# (oh-my-pi) runs them through omp-serve, and Go stays on OpenCode either way
# (docs/opencode-programmer.md, "Local turns on omp").
OPENCODE_FALLBACK_HARNESSES = ("opencode", "omp")
# The first member's omp-serve port; the rest count up from it, like opencode's.
OMP_SERVE_PORT_BASE = 4196
# What the model is called in omp's models.yml. Not the file's path, which is
# what opencode is given: omp's `--model home/<id>` splits on the slash. The
# server serves one model and does not check the name.
OMP_MODEL_ID = "programmer-local"
# The levels Qwen4's chat template takes (it errors on any other word), and
# the request fields Strata reads beside them.
OMP_THINKING_LEVELS = ("off", "low", "high", "xhigh")
# The cloud model's levels: omp's own range, which Anthropic's models take.
OMP_CLOUD_THINKING_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")


def omp_cloud_thinking(cfg: dict) -> str:
    """`cloud.opencode.cloud_thinking`, or "" (unset: the local model's level)."""
    value = str(((cfg.get("cloud") or {}).get("opencode") or {}).get("cloud_thinking") or "").strip()
    if value and value not in OMP_CLOUD_THINKING_LEVELS:
        raise SystemExit("cloud.opencode.cloud_thinking is one of "
                         + ", ".join(OMP_CLOUD_THINKING_LEVELS) + ", or unset")
    return value
OMP_SAMPLING_KEYS = ("presence_penalty", "reasoning_budget_tokens", "temperature",
                     "top_p", "top_k", "min_p")
_FALLBACK_MODEL_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}(:[A-Za-z0-9._-]{1,63})?"
                                r"|/var/lib/home-stack/models/[\w./-]{1,300}\.(gguf|strata)")


def opencode_fallback(cfg: dict) -> dict:
    """`cloud.opencode.fallback`, checked, or {} when there is none.

    `model` is an Ollama model name (read from Ollama's store) or a .gguf (or,
    for Strata, a .strata pack) under the models directory -- checked by shape, because it ends up on a command
    line. It must fit the card whole: a model that spills onto the CPU is what
    the household turned down. `gpu` is the card it borrows (the Studio's), and
    `context` the window, one slot.
    """
    conf = ((cfg.get("cloud") or {}).get("opencode") or {}).get("fallback") or {}
    model = str(conf.get("model") or "").strip()
    if not model:
        return {}
    if not _FALLBACK_MODEL_RE.fullmatch(model) or ".." in model:
        raise SystemExit(f"cloud.opencode.fallback.model is {model!r}: an Ollama model name "
                         "or a .gguf or .strata file under /var/lib/home-stack/models")
    try:
        gpu = int(conf.get("gpu", 1))
        context = int(conf.get("context", 65536))
    except (TypeError, ValueError):
        raise SystemExit("cloud.opencode.fallback.gpu and .context are numbers")
    if not 0 <= gpu <= 15 or not 4096 <= context <= 393216:
        raise SystemExit("cloud.opencode.fallback: gpu 0-15, context 4096-393216")
    first = conf.get("first", False)
    if not isinstance(first, bool):
        raise SystemExit("cloud.opencode.fallback.first is true or false")
    pm = programmer_models(cfg)
    if pm:
        first = pm["first"]
    keep_loaded = conf.get("keep_loaded", False)
    if not isinstance(keep_loaded, bool):
        raise SystemExit("cloud.opencode.fallback.keep_loaded is true or false")
    # The card is this model's alone: the Studio and everything that reserves
    # through it live on another card. Then nothing is reserved here, and
    # `keep_loaded` keeps the model up outright rather than while the card is
    # free -- there is nobody to ask, and nobody to make room for.
    own_card = conf.get("own_card", False)
    if not isinstance(own_card, bool):
        raise SystemExit("cloud.opencode.fallback.own_card is true or false")
    lan = conf.get("lan", "off")
    # true/false are the setting's first shape (true was "while reserved").
    lan = {True: "reserved", False: "off"}.get(lan, lan) if isinstance(lan, bool) else lan
    if lan not in OPENCODE_FALLBACK_LAN_MODES:
        raise SystemExit("cloud.opencode.fallback.lan is "
                         + ", ".join(OPENCODE_FALLBACK_LAN_MODES))
    engine = str(conf.get("engine") or "llamacpp").strip()
    if engine not in OPENCODE_FALLBACK_ENGINES:
        raise SystemExit(f"cloud.opencode.fallback.engine is {engine!r}: "
                         + " or ".join(OPENCODE_FALLBACK_ENGINES))
    if model.endswith(".strata") and engine != "strata":
        raise SystemExit("cloud.opencode.fallback: a .strata file is Strata's; set engine: strata")
    if engine == "strata" and not model.endswith(OPENCODE_STRATA_FILES):
        # Strata reads files, not Ollama's store: a split model is named by
        # its first part, and the folder holding it is what it is given (a
        # `.strata` pack's tokenizer and config sit beside it).
        raise SystemExit("cloud.opencode.fallback: Strata serves a .gguf or .strata "
                         "file under /var/lib/home-stack/models, not an Ollama name")
    strata = str(conf.get("strata") or "0.2.24").strip()
    if strata not in OPENCODE_STRATA_IMAGES:
        raise SystemExit(f"cloud.opencode.fallback.strata is {strata!r}: "
                         + " or ".join(OPENCODE_STRATA_IMAGES))
    kv = str(conf.get("kv") or "").strip()
    if kv not in OPENCODE_STRATA_KV:
        raise SystemExit("cloud.opencode.fallback.kv is int8 or unset (the engine's default)")
    strata_set = str(conf.get("strata_set") or "").strip()
    if strata_set and not re.fullmatch(r"([A-Za-z0-9_.-]{1,48}=[A-Za-z0-9_.,:-]{1,48} ?){1,12}", strata_set):
        raise SystemExit(f"cloud.opencode.fallback.strata_set is {strata_set!r}: name=value pairs")
    # Which drafter guesses ahead: Strata's own default when unset (the MTP
    # layer on Qwen4), or dflash2 (a 0.8 GB drafter fetched once), mtp, off.
    drafting = str(conf.get("drafting") or "").strip()
    if drafting not in OPENCODE_STRATA_DRAFTING:
        raise SystemExit("cloud.opencode.fallback.drafting is " + ", ".join(OPENCODE_STRATA_DRAFTING[1:])
                         + " or unset (Strata's default)")
    # Which model the files are, for a build Strata cannot tell from the folder
    # alone (Qwen4's GGUF: family qwen4-35b-a3b, build UD-Q4_K_XL).
    family = str(conf.get("family") or "").strip()
    build = str(conf.get("build") or "").strip()
    for key, value in (("family", family), ("build", build)):
        if value and not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", value):
            raise SystemExit(f"cloud.opencode.fallback.{key} is {value!r}: a name")
    harness = str(conf.get("harness") or "opencode").strip()
    if pm:
        harness = "omp"          # primary/secondary: local and Anthropic both run on omp
    if harness not in OPENCODE_FALLBACK_HARNESSES:
        raise SystemExit(f"cloud.opencode.fallback.harness is {harness!r}: "
                         + " or ".join(OPENCODE_FALLBACK_HARNESSES))
    omp_bin = str(conf.get("omp_bin") or "~/.local/bin/omp").strip()
    if not re.fullmatch(r"~?/[A-Za-z0-9._/-]+", omp_bin) or ".." in omp_bin:
        raise SystemExit(f"cloud.opencode.fallback.omp_bin is {omp_bin!r}: an absolute path")
    try:
        omp_compact = int(conf.get("omp_compact_at", min(160000, context * 5 // 8)))
    except (TypeError, ValueError):
        raise SystemExit("cloud.opencode.fallback.omp_compact_at is a number")
    if not 2048 <= omp_compact < context:
        raise SystemExit("cloud.opencode.fallback.omp_compact_at is below the context")
    # How hard an omp turn thinks, and what each request adds to the model's
    # own sampling. Off by default: the Programmer ran without thinking from
    # 2026-11-28. A household that turns it on wants the loop guards beside it
    # (docs/opencode-programmer.md, "Thinking on omp"): long thinking on a
    # low-bit Qwen4 can repeat one line for thousands of tokens.
    omp_thinking = str(conf.get("omp_thinking") or "off").strip()
    if omp_thinking not in OMP_THINKING_LEVELS:
        raise SystemExit("cloud.opencode.fallback.omp_thinking is one of "
                         + ", ".join(OMP_THINKING_LEVELS))
    omp_sampling = conf.get("omp_sampling") or {}
    if not isinstance(omp_sampling, dict):
        raise SystemExit("cloud.opencode.fallback.omp_sampling is a map")
    for key, value in omp_sampling.items():
        if key not in OMP_SAMPLING_KEYS:
            raise SystemExit(f"cloud.opencode.fallback.omp_sampling.{key} is not one of "
                             + ", ".join(OMP_SAMPLING_KEYS))
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0 \
                or (key == "reasoning_budget_tokens" and value != int(value)):
            raise SystemExit(f"cloud.opencode.fallback.omp_sampling.{key} is a number >= 0"
                             + (" (whole tokens)" if key == "reasoning_budget_tokens" else ""))
    return {"model": model, "gpu": gpu, "context": context, "first": first,
            "keep_loaded": keep_loaded, "own_card": own_card, "engine": engine,
            "strata": strata, "kv": kv, "strata_set": strata_set,
            "drafting": drafting, "family": family, "build": build, "lan": lan, "harness": harness, "omp_bin": omp_bin,
            "omp_compact_at": omp_compact, "omp_thinking": omp_thinking,
            "omp_sampling": dict(omp_sampling),
            "provider": OPENCODE_FALLBACK_PROVIDER, "port": OPENCODE_FALLBACK_PORT,
            "backend": OPENCODE_FALLBACK_BACKEND, "lan_port": OPENCODE_FALLBACK_LAN_PORT}


# Everyday Alfred's local model (`cloud.everyday_local`): a Strata pack on the
# Studio's card while nobody else wants the card, and the assistants' cloud
# model whenever it is down (deploy/host/everyday-local.py, nanobot's
# `localFirst`). Its own image pin, apart from STRATA_IMAGE: the Programmer's
# Coder was measured on that one, and Qwen4 on this one (0.2.28, 2026-12-05).
EVERYDAY_LOCAL_IMAGE = "ghcr.io/niko1221/strata:0.2.28-cuda13"
EVERYDAY_LOCAL_CONTAINER = "everyday-local"
EVERYDAY_LOCAL_PORT = 8080
EVERYDAY_LOCAL_PROVIDER = "everyday_local"
EVERYDAY_LOCAL_ROLES = ("everyday", "planner", "subagent")
# Files a .strata pack reads beside it, mounted when present: the PLE table
# (Q8 first, as measured) and the tokenizer folder.
EVERYDAY_LOCAL_EXTRA_FILES = ("Qwen4-35B-A3B-PLE-Q8_0.gguf", "tokenizer")
# Engine settings passed to Strata by default: a conversation checkpoint every
# 4,096 prompt tokens, one near the end, and room for 16. On the engine's
# 16,384 spacing a new conversation re-read ~16k of a ~35k prompt (12 s);
# with these it re-reads ~300 tokens (measured 2026-12-07).
EVERYDAY_LOCAL_STRATA_SET = "prompt-cache-every=4096 prompt-cache-tail=1 prompt-cache=16"
EVERYDAY_LOCAL_EFFORTS = ("none", "low", "medium", "high", "xhigh")
EVERYDAY_LOCAL_SAMPLING = ("temperature", "top_p", "top_k", "min_p", "presence_penalty")


def everyday_local(cfg: dict) -> dict:
    """`cloud.everyday_local`, checked, or {} when there is none.

    `model` is a .strata pack or a folder of GGUF files (Unsloth's split
    UD-Q4_K_XL) under the models directory (checked by shape: it ends up on a
    command line), `build` the size Strata names it by (Compact, UD-Q4_K_XL),
    `served` the id the server answers to and the assistants ask for, `gpu`
    the card it borrows (the Studio's), `context` the window per slot and
    `parallel` the slots, `roles` the ones that go local first. `effort` is
    the thinking the local turn asks for, `sampling` the model's own sampling
    fields -- both for the local model only, so the cloud model a role falls
    back to keeps its own -- and `strata_set` the engine settings."""
    conf = (cfg.get("cloud") or {}).get("everyday_local") or {}
    model = str(conf.get("model") or "").strip()
    if not model:
        return {}
    # By shape only: the files are on the host that runs it, and its script
    # refuses a path that is not there (deploy/host/everyday-local.py).
    if (not re.fullmatch(r"/var/lib/home-stack/models/[\w./-]{1,300}", model) or ".." in model
            or model.endswith((".json", ".txt", ".md", ".sh", ".py"))):
        raise SystemExit(f"cloud.everyday_local.model is {model!r}: a .strata pack, a .gguf, or a "
                         "folder of GGUF files, under /var/lib/home-stack/models")
    try:
        gpu = int(conf.get("gpu", 1))
        context = int(conf.get("context", 65536))
        parallel = int(conf.get("parallel", 2))
    except (TypeError, ValueError):
        raise SystemExit("cloud.everyday_local.gpu, .context and .parallel are numbers")
    if not 0 <= gpu <= 15 or not 4096 <= context <= 262144 or not 1 <= parallel <= 8:
        raise SystemExit("cloud.everyday_local: gpu 0-15, context 4096-262144, parallel 1-8")
    roles = conf.get("roles", ["everyday", "planner"])
    if not isinstance(roles, list) or not roles or any(r not in EVERYDAY_LOCAL_ROLES for r in roles):
        raise SystemExit("cloud.everyday_local.roles is a list of " + ", ".join(EVERYDAY_LOCAL_ROLES))
    build = str(conf.get("build") or "").strip()
    served = str(conf.get("served") or "").strip()
    for key, value in (("build", build), ("served", served)):
        if value and not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value):
            raise SystemExit(f"cloud.everyday_local.{key} is {value!r}")
    if not served:
        raise SystemExit("cloud.everyday_local.served: the model id the server answers to "
                         "(its /v1/models), e.g. qwen4-35b-a3b-compact")
    effort = str(conf.get("effort") or "none").strip()
    if effort not in EVERYDAY_LOCAL_EFFORTS:
        raise SystemExit("cloud.everyday_local.effort is one of " + ", ".join(EVERYDAY_LOCAL_EFFORTS))
    sampling = conf.get("sampling") or {}
    if (not isinstance(sampling, dict) or any(k not in EVERYDAY_LOCAL_SAMPLING for k in sampling)
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in sampling.values())):
        raise SystemExit("cloud.everyday_local.sampling: numbers for " + ", ".join(EVERYDAY_LOCAL_SAMPLING))
    strata_set = str(conf.get("strata_set", EVERYDAY_LOCAL_STRATA_SET) or "").strip()
    if strata_set and not re.fullmatch(r"([A-Za-z0-9_.-]{1,48}=[A-Za-z0-9_.,:-]{1,48} ?){1,12}", strata_set):
        raise SystemExit(f"cloud.everyday_local.strata_set is {strata_set!r}: name=value pairs")
    return {"model": model, "build": build, "served": served, "gpu": gpu, "context": context,
            "parallel": parallel, "roles": roles, "family": str(conf.get("family") or "").strip(),
            "effort": effort, "sampling": dict(sampling), "strata_set": strata_set}


def derive_everyday_local_key(shared_secret: str) -> str:
    """What the local model asks of the assistants. Derived like the
    Programmer's, so a rotated PROXY_SHARED_SECRET rotates it; Strata does not
    serve beyond its own loopback without one."""
    return hashlib.sha256(f"{shared_secret}:everyday-local".encode()).hexdigest()


VISION_GATE_DEFAULTS = {"model": "qwen3-vl:4b", "gpu": "0", "port": 11435, "backend_port": 11439,
                        "context": 16384, "kv": "q8_0", "idle_minutes": 5}


def vision_gate(cfg: dict) -> dict:
    """`cloud.vision_gate`, checked, or {} when the household has none.

    The house's vision model, run by a gate on the host that reserves the
    Studio's card for each burst of pictures (now, stopping a Studio job) and
    gives it back after `idle_minutes`. Consumers name it as an Ollama server
    (`ollama-<id>:<model>`, an entry in cloud.ollama.instances on `port` with
    `managed: false`): the gate speaks Ollama."""
    conf = (cfg.get("cloud") or {}).get("vision_gate")
    if not conf:
        return {}
    if not isinstance(conf, dict):
        raise SystemExit("cloud.vision_gate is a map")
    out = {**VISION_GATE_DEFAULTS, **conf}
    if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,128}", str(out["model"])):
        raise SystemExit(f"cloud.vision_gate.model is {out['model']!r}: an Ollama model name")
    if not re.fullmatch(r"\d{1,2}", str(out["gpu"])):
        raise SystemExit(f"cloud.vision_gate.gpu is {out['gpu']!r}: a card's index")
    for key, lo, hi in (("port", 1024, 65535), ("backend_port", 1024, 65535),
                        ("context", 2048, 262144), ("idle_minutes", 1, 240)):
        try:
            out[key] = int(out[key])
        except (TypeError, ValueError):
            raise SystemExit(f"cloud.vision_gate.{key} is a number")
        if not lo <= out[key] <= hi:
            raise SystemExit(f"cloud.vision_gate.{key} is {out[key]}: {lo} to {hi}")
    if out["port"] == out["backend_port"]:
        raise SystemExit("cloud.vision_gate: port and backend_port are the same")
    if out["kv"] not in ("f16", "q8_0", "q4_0"):
        raise SystemExit("cloud.vision_gate.kv is f16, q8_0 or q4_0")
    out["gpu"] = str(out["gpu"])
    # How many models the gate's server keeps loaded. One, unless the camera
    # reviewer has a model of its own on the gate's port: then two, or chat
    # pictures and clip reviews evict each other's model on every turn --
    # about 8 s a swap, against 0.6 s with both resident, and the pair fit
    # (Qwen3-VL 4B at 16k beside LFM2.5-VL 3B: 8.2 GB on a 12 GB card,
    # measured 2026-12-19). A number in the config wins.
    if out.get("max_models") in (None, ""):
        cams = (cfg.get("services") or {}).get("home-cameras") or {}
        own = str(cams.get("review_model") or "").strip() if isinstance(cams, dict) else ""
        model, provider = split_model(own) if own else ("", "")
        on_gate = any(
            inst.get("port") == out["port"]
            for inst in ollama_instances.instances(cfg)
            if ollama_instances.provider_of(inst["id"]) == provider)
        out["max_models"] = 2 if own and on_gate and model != out["model"] else 1
    try:
        out["max_models"] = int(out["max_models"])
    except (TypeError, ValueError):
        raise SystemExit("cloud.vision_gate.max_models is a number")
    if not 1 <= out["max_models"] <= 3:
        raise SystemExit(f"cloud.vision_gate.max_models is {out['max_models']}: 1 to 3")
    return out


def vision_gate_env(conf: dict, studio: str, shared: str) -> str:
    return "\n".join([
        "# Written by ./home-stack deploy from cloud.vision_gate.",
        f"MODEL={conf['model']}",
        f"GPU={conf['gpu']}",
        f"PORT={conf['port']}",
        f"BACKEND_PORT={conf['backend_port']}",
        f"CONTEXT={conf['context']}",
        f"KV={conf['kv']}",
        f"MAX_MODELS={conf['max_models']}",
        f"IDLE_S={conf['idle_minutes'] * 60}",
        f"STUDIO_URL={studio}",
        f"STUDIO_SECRET={derive_studio_secret(shared) if studio and shared else ''}",
    ]) + "\n"


def write_vision_gate(target, cfg: dict, cfgroot: str, secrets: dict, out) -> None:
    """The host side of `cloud.vision_gate`: settings, script and unit, running
    exactly when the setting is there."""
    conf = vision_gate(cfg)
    if not conf:
        target.run("systemctl --user disable --now vision-gate.service >/dev/null 2>&1; true", check=False)
        return
    user_units = f"{cfgroot}/systemd/user"
    shared = (secrets.get("PROXY_SHARED_SECRET") or "").strip()
    studio = studio_url(cfg)
    if not studio:
        out.warn("cloud.vision_gate has no Studio to reserve the card from; "
                 "the vision model takes the card without asking")
    env_text = vision_gate_env(conf, studio, shared)
    target.run(f"mkdir -p {shlex.quote(user_units)} {shlex.quote(cfgroot)}/home-stack")
    dest_env = f"{cfgroot}/home-stack/vision-gate.env"
    dest_py = f"{cfgroot}/home-stack/vision-gate.py"
    dest_unit = f"{user_units}/vision-gate.service"
    before = "".join(getattr(target.run(f"cat {shlex.quote(f)} 2>/dev/null", check=False, capture=True),
                             "stdout", "") or "" for f in (dest_env, dest_py, dest_unit))
    _push_text(target, env_text, dest_env)
    target.run(f"chmod 600 {shlex.quote(dest_env)}")
    target.push_file(ROOT / "deploy/host/vision-gate.py", dest_py)
    target.push_file(ROOT / "deploy/host/vision-gate.service", dest_unit)
    after = env_text + "".join((ROOT / f).read_text(encoding="utf-8")
                               for f in ("deploy/host/vision-gate.py", "deploy/host/vision-gate.service"))
    verb = "restart" if before != after else "start"
    r = target.run("systemctl --user daemon-reload; "
                   "systemctl --user enable vision-gate.service >/dev/null 2>&1; "
                   f"systemctl --user {verb} vision-gate.service", check=False)
    if getattr(r, "returncode", 1) == 0:
        out.ok(f"vision: {conf['model']} on card {conf['gpu']} through the gate at :{conf['port']}, "
               f"reserving the card per picture, back after {conf['idle_minutes']} idle minutes")
    else:
        out.warn("vision-gate.service did not start; nothing answers pictures")


def write_everyday_local(target, cfg: dict, cfgroot: str, secrets: dict, out) -> None:
    """The host side of `cloud.everyday_local`: its settings, the script and
    the unit, running exactly when the setting is there. Unset, the unit is
    stopped and disabled -- which stops the container and gives the card back."""
    user_units = f"{cfgroot}/systemd/user"
    conf = everyday_local(cfg)
    shared = (secrets.get("PROXY_SHARED_SECRET") or "").strip()
    studio = studio_url(cfg)
    if not conf or not shared or not studio:
        if conf:
            out.warn("cloud.everyday_local is set but "
                     + ("PROXY_SHARED_SECRET is not" if not shared else "there is no Studio to lend the card")
                     + "; everyday Alfred stays on its cloud model")
        target.run("systemctl --user disable --now everyday-local.service >/dev/null 2>&1; true", check=False)
        return
    networks = ["nanobot-net"]
    if "nanobot-house" in ((cfg.get("services") or {})):
        networks.append("nanobot-house-house_default")
    env_text = "\n".join([
        "# Written by ./home-stack deploy from cloud.everyday_local.",
        f"MODEL={conf['model']}",
        f"BUILD={conf['build']}",
        f"FAMILY={conf['family']}",
        f"GPU={conf['gpu']}",
        f"CONTEXT={conf['context']}",
        f"PARALLEL={conf['parallel']}",
        f"STRATA_SET={conf['strata_set']}",
        "KV=int8",
        f"IMAGE={EVERYDAY_LOCAL_IMAGE}",
        f"CONTAINER={EVERYDAY_LOCAL_CONTAINER}",
        f"NETWORKS={' '.join(networks)}",
        f"EXTRA_FILES={':'.join(EVERYDAY_LOCAL_EXTRA_FILES)}",
        f"API_KEY={derive_everyday_local_key(shared)}",
        f"STUDIO_URL={studio}",
        f"STUDIO_SECRET={derive_studio_secret(shared)}",
        f"STATE_FILE={cfgroot}/home-stack/everyday-local.state.json",
    ]) + "\n"
    target.run(f"mkdir -p {shlex.quote(user_units)} {shlex.quote(cfgroot)}/home-stack")
    dest_env = f"{cfgroot}/home-stack/everyday-local.env"
    dest_py = f"{cfgroot}/home-stack/everyday-local.py"
    before = "".join(getattr(target.run(f"cat {shlex.quote(f)} 2>/dev/null", check=False, capture=True),
                             "stdout", "") or "" for f in (dest_env, dest_py))
    tmp = Path(tempfile.mkstemp(suffix=".env")[1])
    tmp.write_text(env_text, encoding="utf-8")
    try:
        target.push_file(tmp, dest_env)
        target.run(f"chmod 600 {shlex.quote(dest_env)}")
    finally:
        tmp.unlink(missing_ok=True)
    target.push_file(ROOT / "deploy/host/everyday-local.py", dest_py)
    target.push_file(ROOT / "deploy/host/everyday-local.service", f"{user_units}/everyday-local.service")
    after = env_text + (ROOT / "deploy/host/everyday-local.py").read_text(encoding="utf-8")
    target.run("systemctl --user daemon-reload", check=False)
    verb = "restart" if before != after else "start"
    r = target.run(f"systemctl --user enable everyday-local.service >/dev/null 2>&1; "
                   f"systemctl --user {verb} everyday-local.service", check=False)
    if getattr(r, "returncode", 1) == 0:
        out.ok(f"everyday Alfred runs {Path(conf['model']).name} on card {conf['gpu']} while the "
               f"card is free ({conf['context']} x {conf['parallel']}), its cloud model otherwise")
    else:
        out.warn("everyday-local.service did not start; everyday Alfred stays on its cloud model")


def derive_programmer_local_key(shared_secret: str) -> str:
    """The key the Programmer's local model asks of every caller: opencode on
    this machine, and a coding client of the household's own on the LAN, which
    the admin page shows it to. Derived like the Studio's, so a rotated
    PROXY_SHARED_SECRET rotates it on the next deploy. Strata will not serve
    without one, and the LAN listener must not serve without one either."""
    return hashlib.sha256(f"{shared_secret}:programmer-local".encode()).hexdigest()


def programmer_local_hold_file(cfg: dict) -> str:
    """Where the admin page writes "keep the model up until": in its own state
    directory, which it mounts at the same path, and which a user .path unit on
    the host watches (programmer-local-hold.path). "" without a state path."""
    state = str((base_paths(cfg) or {}).get("state") or "").rstrip("/")
    return f"{state}/admin/programmer-local/hold.json" if state else ""


PROGRAMMER_LOCAL_UNITS = ("programmer-local.socket", "programmer-local-proxy.service",
                          "programmer-local.service", "programmer-local-hold.service",
                          "programmer-local-hold-sync.service",
                          "programmer-local-lan-use.service",
                          "programmer-local-lan-revive.service",
                          "programmer-local-lan-revive.timer",
                          "programmer-local-keep.service", "programmer-local-warm.service")
# What answers the LAN on demand: checks the key before anything is started.
PROGRAMMER_LOCAL_LAN_GATE = "programmer-local-lan-gate.py"
# Rendered from `lan` (render_programmer_local_units), with the .path beside them.
PROGRAMMER_LOCAL_LAN_UNITS = ("programmer-local-lan.socket", "programmer-local-lan-proxy.service")


def render_programmer_local_units(fallback: dict, hold_file: str) -> dict[str, str]:
    """The units that carry a configured value, rendered rather than copied:
    the .path watching the admin page's hold file, and the LAN socket and its
    proxy. `lan` "off" listens on loopback only (still useful: a client on
    this machine), "reserved" on every address; both open and close with the
    reservation, and the proxy has no idle exit. "demand" listens always and
    hands each connection to programmer-local-lan-gate.py, which answers 401
    to anything without the key and starts the model only for a request that
    has it; fifteen idle minutes end the gate, and its stop lets the model go."""
    mode = fallback.get("lan") or "off"
    demand = mode == "demand"
    listen = f"{'127.0.0.1' if mode == 'off' else '0.0.0.0'}:{fallback['lan_port']}"
    when = "on demand" if demand else "while reserved"
    with_hold = [] if demand else ["PartOf=programmer-local-hold.service"]
    return {
        "programmer-local-hold.path": "\n".join([
            "# Written by ./home-stack deploy. Watches the admin page's \"reserve the",
            "# card for coding\" file; a change starts or stops the hold.",
            "[Unit]",
            "Description=The Programmer's local model (reservations from the admin page)",
            "",
            "[Path]",
            f"PathModified={hold_file}",
            "Unit=programmer-local-hold-sync.service",
            "",
            "[Install]",
            "WantedBy=default.target",
            ""]),
        "programmer-local-lan.socket": "\n".join([
            "# Written by ./home-stack deploy. The model for a coding client on the",
            ("# LAN, always: the first request reserves the Studio's card and loads it."
             if demand else
             "# LAN, only while the card is reserved for coding (with the hold)."),
            "# The model asks for its key.",
            "[Unit]",
            f"Description=The Programmer's local model (LAN, {when})",
            *with_hold,
            "",
            "[Socket]",
            f"ListenStream={listen}",
            "Service=programmer-local-lan-proxy.service",
            "",
            *(["[Install]", "WantedBy=sockets.target", ""] if demand else [])]),
        "programmer-local-lan-proxy.service": "\n".join([
            "# Written by ./home-stack deploy. Answers the LAN on demand: the key is",
            "# checked before the model is started (programmer-local-lan-gate.py), and",
            "# fifteen idle minutes end it -- and, through ExecStopPost, the model's use.",
            "[Unit]",
            "Description=The Programmer's local model (LAN gate, on demand)",
            # No start limit: a gate that exits is started again by the next
            # connection. One that crashes at every connection still trips
            # the socket's own trigger limit, and the revive timer brings the
            # socket back five minutes later.
            "StartLimitIntervalSec=0",
            "",
            "[Service]",
            "EnvironmentFile=%h/.config/home-stack/programmer-local.env",
            f"ExecStart=/usr/bin/python3 -I %h/.config/home-stack/{PROGRAMMER_LOCAL_LAN_GATE}",
            "ExecStopPost=/usr/bin/systemctl --user stop programmer-local-lan-use.service",
            ""] if demand else [
            "# Written by ./home-stack deploy. Forwards the LAN socket to the model.",
            "# No idle exit: the reservation decides how long the model stays.",
            "[Unit]",
            "Description=The Programmer's local model (LAN proxy, while reserved)",
            "Requires=programmer-local.service",
            "After=programmer-local.service",
            "PartOf=programmer-local-hold.service",
            "",
            "[Service]",
            f"ExecStart=/usr/lib/systemd/systemd-socket-proxyd 127.0.0.1:{fallback['backend']}",
            ""]),
    }


def programmer_local_warm_env(cfgroot: str, fallback: dict, studio: str, shared: str) -> str:
    """everyday-local.py's settings for keeping the Programmer's model loaded
    while the card is free: it drives programmer-local-keep.service, and the
    Programmer's own reservation is not somebody else wanting the card."""
    return "\n".join([
        "# Written by ./home-stack deploy from cloud.opencode.fallback.keep_loaded.",
        "UNIT=programmer-local-keep.service",
        "MODEL_UNIT=programmer-local.service",
        "IGNORE_HOLDERS=Programmer",
        f"GPU={fallback['gpu']}",
        "TENANT_USER=programmer",
        "TENANT_NAME=Programmer (kept loaded)",
        f"STUDIO_URL={studio}",
        f"STUDIO_SECRET={derive_studio_secret(shared) if studio else ''}",
        f"STATE_FILE={cfgroot}/home-stack/programmer-local-warm.state.json",
    ]) + "\n"


def _write_programmer_local_warm(target, cfgroot: str, fallback: dict, studio: str,
                                 shared: str, out) -> None:
    """`keep_loaded`: the loop that keeps the model up while the card is free.
    Off, the loop is stopped and the model goes back to loading on demand
    (the keep unit goes with the loop, and a turn in progress keeps the model
    until it is done). Without a Studio there is nobody to ask whether the
    card is free, so nothing is kept loaded."""
    if fallback.get("keep_loaded") and fallback.get("own_card"):
        # Its own card: no loop asking whether the card is free, just the
        # keep unit, which holds the model up for good.
        target.run("systemctl --user disable --now programmer-local-warm.service >/dev/null 2>&1; true",
                   check=False)
        r = target.run("systemctl --user enable --now programmer-local-keep.service", check=False)
        if getattr(r, "returncode", 1) == 0:
            out.ok(f"the Programmer's {Path(fallback['model']).name} stays loaded on card "
                   f"{fallback['gpu']}, its own")
        else:
            out.warn("programmer-local-keep.service did not start; the model loads on demand")
        return
    if not fallback.get("keep_loaded") or not studio:
        target.run("systemctl --user disable --now programmer-local-warm.service >/dev/null 2>&1; "
                   "systemctl --user disable --now programmer-local-keep.service >/dev/null 2>&1; true",
                   check=False)
        if fallback.get("keep_loaded"):
            out.warn("cloud.opencode.fallback.keep_loaded needs the Studio to say when the card "
                     "is free; with no Studio the model loads on demand")
        return
    env_text = programmer_local_warm_env(cfgroot, fallback, studio, shared)
    dest_env = f"{cfgroot}/home-stack/programmer-local-warm.env"
    dest_py = f"{cfgroot}/home-stack/everyday-local.py"
    before = "".join(getattr(target.run(f"cat {shlex.quote(f)} 2>/dev/null", check=False, capture=True),
                             "stdout", "") or "" for f in (dest_env, dest_py))
    _push_text(target, env_text, dest_env)
    target.run(f"chmod 600 {shlex.quote(dest_env)}")
    target.push_file(ROOT / "deploy/host/everyday-local.py", dest_py)
    after = env_text + (ROOT / "deploy/host/everyday-local.py").read_text(encoding="utf-8")
    verb = "restart" if before != after else "start"
    # The loop starts and stops the keep unit; enabled, it would start at boot
    # whether the card is free or not.
    target.run("systemctl --user disable programmer-local-keep.service >/dev/null 2>&1; true", check=False)
    r = target.run("systemctl --user daemon-reload; "
                   "systemctl --user enable programmer-local-warm.service >/dev/null 2>&1; "
                   f"systemctl --user {verb} programmer-local-warm.service", check=False)
    if getattr(r, "returncode", 1) == 0:
        out.ok(f"the Programmer's {Path(fallback['model']).name} stays loaded on card "
               f"{fallback['gpu']} while nobody else wants the card")
    else:
        out.warn("programmer-local-warm.service did not start; the model loads on demand")


def programmer_local_lan_command(mode: str, changed: bool = True) -> str:
    """What a deploy runs to put the LAN socket in `mode`, whatever it was in.

    When the deploy rewrote the LAN units (`changed`), the proxy stops first,
    because a running systemd-socket-proxyd keeps its own copy of the
    listening socket and systemd refuses to start a socket whose service is
    still running; then the socket restarts. That cuts a LAN request in
    flight, and in "demand" can unload the model -- the price of new units
    taking effect, so it is paid only when they are new. Units left as they
    were are only started or stopped: a deploy that changes nothing here cuts
    nothing (and still revives a socket that failed).

    "demand" then opens the socket for good. Otherwise it opens only while a
    reservation wants it -- the hold running, or queued behind the model's
    load (a *start* job with the unit still inactive), which pulled the socket
    in through Wants=. A stop job is a reservation ending: the socket goes
    with it. The revive timer runs in "demand" only."""
    stop_proxy = ("systemctl --user stop programmer-local-lan-proxy.service >/dev/null 2>&1; "
                  if changed else "")
    start = "restart" if changed else "start"
    if mode == "demand":
        return (stop_proxy + "systemctl --user enable programmer-local-lan.socket >/dev/null 2>&1; "
                "systemctl --user enable --now programmer-local-lan-revive.timer >/dev/null 2>&1; "
                # A failed socket (or gate) refuses a plain start until reset.
                "if systemctl --user is-failed -q programmer-local-lan.socket "
                "programmer-local-lan-proxy.service; then systemctl --user reset-failed "
                "programmer-local-lan.socket programmer-local-lan-proxy.service; fi; "
                f"systemctl --user {start} programmer-local-lan.socket")
    return (stop_proxy + "systemctl --user disable programmer-local-lan.socket >/dev/null 2>&1; "
            "systemctl --user disable --now programmer-local-lan-revive.timer >/dev/null 2>&1; "
            "if systemctl --user is-active -q programmer-local-hold.service "
            "|| systemctl --user list-jobs --no-legend 2>/dev/null "
            "| awk '$2 == \"programmer-local-hold.service\" && $3 == \"start\" {f=1} END {exit !f}'; then "
            f"systemctl --user {start} programmer-local-lan.socket; else "
            "systemctl --user stop programmer-local-lan.socket; fi")


def _push_text(target, text: str, dest: str) -> None:
    """Write `text` to `dest` on the target, through a temporary file."""
    tmp = Path(tempfile.mkstemp(suffix=".unit")[1])
    tmp.write_text(text, encoding="utf-8")
    try:
        target.push_file(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def _close_programmer_local_lan(target, cfg: dict, fallback: dict, user_units: str) -> None:
    """A setup the deploy cannot write leaves the LAN as `off`: loopback only,
    while reserved. The units are rewritten, not just the socket stopped: a
    reservation pulls the socket in (Wants= on the hold), and would otherwise
    open the last one written -- after `demand`, a socket on every address
    that no reservation closes and whose proxy loads the model on the first
    connection. The next deploy that can write the setup writes `lan` again."""
    units = render_programmer_local_units(dict(fallback, lan="off"),
                                          programmer_local_hold_file(cfg))
    target.run(f"mkdir -p {shlex.quote(user_units)}", check=False)
    for name in PROGRAMMER_LOCAL_LAN_UNITS:
        _push_text(target, units[name], f"{user_units}/{name}")
    target.run("systemctl --user daemon-reload", check=False)
    target.run(programmer_local_lan_command("off"), check=False)


OMP_MIN_VERSION = (18, 12)


SERVE_INSTANCE_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def serve_instances(listing: str, prefix: str) -> set:
    """The instance names of `<prefix>@<name>.service` in a systemctl listing
    or a directory of unit links, matched exactly -- a loose parse here stops
    somebody's working server."""
    found = set()
    for token in (listing or "").split():
        token = token.rsplit("/", 1)[-1]
        if token.startswith(prefix + "@") and token.endswith(".service"):
            name = token[len(prefix) + 1:-len(".service")]
            if SERVE_INSTANCE_RE.fullmatch(name):
                found.add(name)
    return found


def retire_serve_units(target, prefix: str, keep: list, cfgroot: str, out,
                       env_file: str = "") -> list:
    """Stop and disable every `<prefix>@<member>` not in *keep*; with
    *env_file* (`{m}` for the member, under *cfgroot*), delete its env file too,
    which for omp-serve holds the Anthropic key. Returns who was retired."""
    listing = target.run(
        f"systemctl --user list-units --all --plain --no-legend {shlex.quote(prefix + '@*')} "
        f"2>/dev/null; ls {shlex.quote(cfgroot)}/systemd/user/*.wants/ 2>/dev/null || true",
        capture=True, check=False)
    gone = sorted(serve_instances(getattr(listing, "stdout", "") or "", prefix) - set(keep))
    for member in gone:
        target.run(f"systemctl --user disable --now {shlex.quote(f'{prefix}@{member}')}",
                   check=False)
        if env_file:
            target.run(f"rm -f {shlex.quote(cfgroot + '/' + env_file.format(m=member))}",
                       check=False)
    if gone:
        out.ok(f"{prefix} stopped for {', '.join(gone)}: no longer theirs to run")
    return gone


def write_omp_serve(target, cfg: dict, cfgroot: str, root: str, members: list,
                    env: dict, secrets: dict, fallback: dict, gen, out) -> None:
    """Each member's omp-serve: the local model's Programmer turns on omp.

    Beside that member's opencode config (`<root>/<member>/omp`), and written
    the same way: everything omp reads at startup is hashed, and the unit is
    restarted only when that changed -- a restart stops every conversation's
    omp, which is a turn cut off for whoever was in one.

    Fails closed. No password, no guard, or an omp too old to have the RPC
    frames omp-serve reads, and nothing is started: the portal then finds no
    omp-serve and runs the local turn on opencode, as before.
    """
    shared = (secrets.get("PROXY_SHARED_SECRET") or "").strip()
    if not shared:
        out.warn("omp-serve needs PROXY_SHARED_SECRET for its password; not started")
        return
    omp_bin = fallback["omp_bin"]
    seen = target.run(f"{shlex.quote(omp_bin) if not omp_bin.startswith('~') else omp_bin} "
                      "--version 2>/dev/null || true", capture=True, check=False)
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", getattr(seen, "stdout", "") or "")
    if not m or (int(m[1]), int(m[2])) < OMP_MIN_VERSION:
        out.warn(f"omp at {omp_bin} is {'missing' if not m else m[0]}; omp-serve needs "
                 f"{'.'.join(map(str, OMP_MIN_VERSION))} or later and was not started, so the "
                 "local model's turns stay on opencode")
        return
    home = target.run('echo "$HOME"', capture=True).stdout.strip()
    paths = base_paths(cfg) or {}
    state = str(paths.get("state") or "").rstrip("/")
    workspace = f"{state}/nanobot-code-workspace" if state else ""
    hs = f"{cfgroot}/home-stack"
    user_units = f"{cfgroot}/systemd/user"
    target.run(f"mkdir -p {shlex.quote(hs)}/omp {shlex.quote(user_units)}")
    shared_files = {"omp-serve.py": ROOT / "deploy/host/omp-serve.py",
                    "omp/guard.ts": ROOT / "deploy/host/omp/guard.ts"}
    common = hashlib.sha256()
    for dest, src in shared_files.items():
        target.push_file(src, f"{hs}/{dest}")
        common.update(src.read_bytes())
    unit_src = ROOT / "deploy/host/omp-serve@.service"
    target.push_file(unit_src, f"{user_units}/omp-serve@.service")
    common.update(unit_src.read_bytes())
    target.run("systemctl --user daemon-reload", check=False)

    persona_src = (ROOT / "deploy/host/opencode/agents" / PROGRAMMER_AGENT).read_text(encoding="utf-8")
    coders = programmer_coders(cfg)
    search = house_search_url(cfg)
    password = derive_omp_password(shared)
    cloud_model = omp_cloud_model(cfg)
    anthropic_key = (secrets.get("ANTHROPIC_API_KEY") or "").strip()
    openai_key = (secrets.get("OPENAI_API_KEY") or "").strip()
    if cloud_model and not {"anthropic": anthropic_key, "openai": openai_key}[cloud_model.split("/", 1)[0]]:
        out.warn(f"the Programmer's model is {cloud_model} but its maker's API key is empty; "
                 "its cloud turns stay on opencode")
        cloud_model = ""
    started, unchanged, failed = [], [], []
    for index, member in enumerate(members):
        agent = f"{root}/{member}/omp"
        target.run(f"mkdir -p {shlex.quote(agent)}")
        digest = common.copy()
        files = {
            "models.yml": build_omp_models(fallback),
            "config.yml": build_omp_settings(fallback, search),
            "mcp.json": build_omp_mcp(member, env.get(
                f"ALFRED_MCP_TOKEN_{member_env_suffix(member)}", ""), gen.port_for(cfg, member)),
            "persona.md": build_omp_persona(apply_household_language(
                programmer_persona(persona_src, member in coders), cfg)),
            "guard.json": build_omp_guard(workspace=workspace,
                                          improve=f"{state}/improve" if state else "",
                                          member=member, home=home),
        }
        files["serve.env"] = (
            f"# Written by ./home-stack deploy for {member}.\n"
            f"OMP_SERVE_PORT={OMP_SERVE_PORT_BASE + index}\n"
            f"OMP_SERVE_PASSWORD={password}\n"
            f"OMP_BIN={omp_bin.replace('~', home, 1) if omp_bin.startswith('~') else omp_bin}\n"
            f"OMP_MODEL={fallback['provider']}/{OMP_MODEL_ID}\n"
            + omp_cloud_env(cloud_model, anthropic_key, openai_key) +
            f"OMP_THINKING={fallback.get('omp_thinking') or 'off'}\n"
            + (f"OMP_CLOUD_THINKING={omp_cloud_thinking(cfg)}\n" if omp_cloud_thinking(cfg) else "") +
            f"OMP_TOOLS={OMP_TOOLS}{',web_search' if search else ''}\n"
            f"OMP_SERVE_CWD={workspace}/{member}\n"
            f"OMP_PERSONA={agent}/persona.md\n"
            f"OMP_GUARD={hs}/omp/guard.ts\n"
            f"GUARD_CONFIG={agent}/guard.json\n"
            f"PI_CODING_AGENT_DIR={agent}\n")
        for name, body in files.items():
            digest.update(name.encode() + b"\0" + body.encode("utf-8"))
            tmp = Path(tempfile.mkstemp()[1])
            tmp.write_text(body, encoding="utf-8")
            dest = (f"{hs}/omp-serve-{member}.env" if name == "serve.env" else f"{agent}/{name}")
            try:
                target.push_file(tmp, dest)
                target.run(f"chmod 600 {shlex.quote(dest)}")
            finally:
                tmp.unlink(missing_ok=True)
        target.run(f"systemctl --user enable omp-serve@{member}", check=False)
        marker = f"{agent}/.config-digest"
        want = digest.hexdigest()
        was = target.run(f"cat {shlex.quote(marker)} 2>/dev/null || true", capture=True, check=False)
        live = target.run(f"systemctl --user is-active --quiet omp-serve@{member}", check=False)
        if getattr(was, "stdout", "").strip() == want and getattr(live, "returncode", 1) == 0:
            unchanged.append(member)
            continue
        ok = getattr(target.run(f"systemctl --user restart omp-serve@{member}", check=False),
                     "returncode", 1) == 0
        (started if ok else failed).append(member)
        if ok:
            target.run(f"printf %s {shlex.quote(want)} > {shlex.quote(marker)}", check=False)
    if started:
        out.ok(f"omp-serve written for {', '.join(started)}; restarted")
    if unchanged:
        out.ok(f"omp-serve unchanged for {', '.join(unchanged)}; left running")
    if failed:
        out.warn(f"omp-serve did not start for {', '.join(failed)}; their local turns stay on "
                 f"opencode. `journalctl --user -u omp-serve@{failed[0]}` says why")


def write_programmer_local(target, cfg: dict, cfgroot: str, fallback: dict,
                           secrets: dict, out) -> None:
    """The host side of the Programmer's local fallback: its settings, its
    script and its three units, with the socket on exactly when a fallback is
    configured. Off, the socket is stopped and disabled and the model with it,
    so a household that removes the setting gets its card back at once."""
    user_units = f"{cfgroot}/systemd/user"
    if not fallback:
        # One unit at a time, and the stop apart from the disable:
        # `systemctl disable` fails the whole call on a unit file that does
        # not exist (one a deploy never wrote), and `--now` then stops none
        # of them -- the socket would stay up.
        target.run("for u in programmer-local-warm.service programmer-local-keep.service "
                   "programmer-local.socket "
                   "programmer-local-hold.path programmer-local-hold.service "
                   "programmer-local-lan.socket programmer-local-lan-proxy.service "
                   "programmer-local-lan-use.service programmer-local-lan-revive.timer "
                   "programmer-local-proxy.service programmer-local.service; do "
                   "systemctl --user disable \"$u\" >/dev/null 2>&1; "
                   "systemctl --user stop \"$u\" >/dev/null 2>&1; done; true",
                   check=False)
        return
    import llamacpp  # noqa: PLC0415 -- only the Programmer's fallback needs it
    build = llamacpp.build_dir("vanilla")
    if fallback["engine"] == "llamacpp" and not (build / "bin" / "llama-server").is_file():
        out.warn("cloud.opencode.fallback is set but llama.cpp is not built; run "
                 "./home-stack llamacpp build -- the Programmer has no local model until then")
        _close_programmer_local_lan(target, cfg, fallback, user_units)
        return
    # A card of its own has no Studio to reserve it from (programmer-local.sh
    # then skips the reservation: "no Studio to reserve the card from").
    studio = "" if fallback.get("own_card") else studio_url(cfg)
    shared = (secrets.get("PROXY_SHARED_SECRET") or "").strip()
    if not shared:
        out.warn("cloud.opencode.fallback is set but PROXY_SHARED_SECRET is not; "
                 "the local model has no key to ask for, so it is not set up")
        _close_programmer_local_lan(target, cfg, fallback, user_units)
        return
    hold_file = programmer_local_hold_file(cfg)
    env_text = "\n".join([
        "# Written by ./home-stack deploy from cloud.opencode.fallback.",
        f"ENGINE={fallback['engine']}",
        f"MODEL={fallback['model']}",
        f"GPU={fallback['gpu']}",
        f"CONTEXT={fallback['context']}",
        f"BACKEND_PORT={fallback['backend']}",
        f"LLAMA_BIN={build / 'bin'}",
        f"STRATA_IMAGE={OPENCODE_STRATA_IMAGES[fallback.get('strata') or '0.2.24']}",
        f"KV={fallback.get('kv') or ''}",
        f"FAMILY={fallback.get('family') or ''}",
        f"BUILD={fallback.get('build') or ''}",
        f"STRATA_SET={fallback.get('strata_set') or ''}",
        f"DRAFTING={fallback.get('drafting') or ''}",
        f"API_KEY={derive_programmer_local_key(shared)}",
        f"HOLD_FILE={hold_file}",
        # The Studio owns the card this borrows; empty when there is no Studio.
        f"STUDIO_URL={studio}",
        f"STUDIO_SECRET={derive_studio_secret(shared) if studio else ''}",
    ]) + "\n"
    target.run(f"mkdir -p {shlex.quote(user_units)} {shlex.quote(cfgroot)}/home-stack")
    tmp = Path(tempfile.mkstemp(suffix=".env")[1])
    tmp.write_text(env_text, encoding="utf-8")
    try:
        dest = f"{cfgroot}/home-stack/programmer-local.env"
        target.push_file(tmp, dest)
        target.run(f"chmod 600 {shlex.quote(dest)}")
    finally:
        tmp.unlink(missing_ok=True)
    target.push_file(ROOT / "deploy/host/programmer-local.sh",
                     f"{cfgroot}/home-stack/programmer-local.sh")
    target.run(f"chmod 700 {shlex.quote(cfgroot)}/home-stack/programmer-local.sh")
    gate_dest = f"{cfgroot}/home-stack/{PROGRAMMER_LOCAL_LAN_GATE}"
    gate_text = (ROOT / "deploy/host" / PROGRAMMER_LOCAL_LAN_GATE).read_text(encoding="utf-8")
    gate_changed = getattr(target.run(f"cat {shlex.quote(gate_dest)} 2>/dev/null", check=False,
                                      capture=True), "stdout", None) != gate_text
    target.push_file(ROOT / "deploy/host" / PROGRAMMER_LOCAL_LAN_GATE, gate_dest)
    for unit_file in PROGRAMMER_LOCAL_UNITS:
        target.push_file(ROOT / "deploy/host" / unit_file, f"{user_units}/{unit_file}")
    rendered = render_programmer_local_units(fallback, hold_file)
    # Read before they are overwritten: LAN units this deploy leaves as they
    # were must not cost a LAN client its request or its loaded model.
    lan_changed = any(
        getattr(target.run(f"cat {shlex.quote(f'{user_units}/{name}')} 2>/dev/null",
                           check=False, capture=True), "stdout", None) != rendered[name]
        for name in PROGRAMMER_LOCAL_LAN_UNITS)
    for unit_file, text in rendered.items():
        _push_text(target, text, f"{user_units}/{unit_file}")
    if hold_file:
        # The page writes the file; the directory must exist for the .path to
        # watch it, and an absent file reads as "not reserved".
        target.run(f"mkdir -p {shlex.quote(str(Path(hold_file).parent))}")
    target.run("systemctl --user daemon-reload", check=False)
    if hold_file:
        target.run("systemctl --user enable --now programmer-local-hold.path", check=False)
    # A new gate is new code in a process that may be running the old one.
    lan_changed = lan_changed or (gate_changed and fallback["lan"] == "demand")
    lan = target.run(programmer_local_lan_command(fallback["lan"], lan_changed), check=False)
    lan_ok = getattr(lan, "returncode", 1) == 0
    if not lan_ok:
        out.warn(f"programmer-local-lan.socket did not start; nothing answers on "
                 f":{fallback['lan_port']} until it does")
    _write_programmer_local_warm(target, cfgroot, fallback, studio, shared, out)
    enabled = target.run("systemctl --user enable --now programmer-local.socket", check=False)
    if getattr(enabled, "returncode", 1) == 0:
        out.ok(f"the Programmer falls back to {fallback['model']} on card {fallback['gpu']} "
               f"when OpenCode Go is out (started on demand, pausing the Studio)"
               + (f"; on demand on the LAN at :{fallback['lan_port']}"
                  if fallback["lan"] == "demand" and lan_ok else ""))
    else:
        out.warn("programmer-local.socket did not start; the Programmer has no local fallback")


def enabled_providers(cfg: dict, secrets: dict, endpoints: dict) -> set[str]:
    """Which providers a model may actually name.

    `endpoints` covers the two Ollamas, which need an address as well as a
    credential. The rest need only their key, so the key is the whole answer --
    and an empty one means the provider is off rather than broken.
    """
    on = {p for p in endpoints
          if p == "ollama_cloud" or ollama_instances.is_local_provider(p)}
    on.add("custom")                      # OpenCode Zen, required for the unit
    for provider, key in (("openrouter", "OPENROUTER_API_KEY"),
                          ("together_ai", "TOGETHER_API_KEY"),
                          ("openai", "OPENAI_API_KEY"),
                          ("anthropic", "ANTHROPIC_API_KEY"),
                          ("nanogpt", "NANOGPT_API_KEY")):
        if secrets.get(key, ""):
            on.add(provider)
    if openai_compatible_endpoint(cfg, secrets)[0]:
        on.add("openai_compatible")
    # The Programmer's local model, which the Private chat may borrow: on when
    # there is one and the shared secret its key is derived from.
    if opencode_fallback(cfg) and (secrets.get("PROXY_SHARED_SECRET") or "").strip():
        on.add(PROGRAMMER_LOCAL_PROVIDER)
    return on


def check_models_reachable(cfg: dict, providers: set) -> None:
    """Refuse a model whose provider is switched off.

    Naming `ollama-cloud:` with no key does not degrade to anything -- the
    container starts and every turn fails -- so it is better said while
    somebody is looking at a deploy.

    This used to be told only about the Ollamas, so a model on any of the four
    other providers skipped the check entirely: `openrouter:` with no key
    deployed green and failed at the first call, which is the same silence the
    missing provider block produced.
    """
    for persona, value in ((cfg.get("assistant") or {}).get("models") or {}).items():
        _, provider = split_model(value)
        if provider in providers:
            continue
        need = PROVIDER_REQUIREMENT.get(provider) or (
            f"a cloud.ollama.instances entry with id "
            f"{ollama_instances.id_of_provider(provider)!r}"
            if ollama_instances.is_local_provider(provider) else provider)
        raise DeployError(
            f"assistant.models.{persona} is {value!r}, but {need} is not set.\n"
            f"    Set it, or choose a model from another provider."
        )


# The roles whose consumer calls the provider itself instead of going through
# nanobot: home-core's chat titler and Paperless's AI.
DIRECT_ROLES = ("titles", "documents")


def check_direct_models(cfg: dict) -> None:
    """Refuse a `titles` or `documents` model its consumer cannot call.

    Both consumers speak `/v1/chat/completions` and nothing else. OpenCode
    Zen serves its GPT-5-class models on `/v1/responses` only and answers
    500 on chat completions -- nanobot copes because its provider routes by
    model, but these two have no such routing. The turn would not fail
    loudly: the titler returns '' on any error, so the chat simply never gets
    a name, and Paperless logs one failure per scan.

    The rule is `wants_responses()` in deploy/models.py, loaded rather than
    copied: it is one of the three copies that already exist, and it lives
    beside this file.
    """
    models = (cfg.get("assistant") or {}).get("models") or {}
    wants_responses = _generator("models").wants_responses
    for role in DIRECT_ROLES:
        value = str(models.get(role) or "").strip()
        name, provider = split_model(value)
        if value and provider == "custom" and wants_responses(name):
            raise DeployError(
                f"assistant.models.{role} is {value!r}, which OpenCode Zen "
                f"serves on /v1/responses only.\n    "
                f"{'The chat titler' if role == 'titles' else 'Paperless'} "
                f"calls /v1/chat/completions, where that model answers 500. "
                f"Choose a non-GPT-5 model, or one on another provider."
            )


def check_fallback_model(cfg: dict) -> None:
    """Refuse a fallback that cannot rescue anything.

    `assistant.models.fallback` is the model every hosted role swings onto when
    the one it asked for keeps erroring. Two ways to write one that looks
    configured and is not, and neither shows up until the outage it exists for:

    A fallback **already in use** rescues nothing on that route: the retry
    ladder exhausts against a model, and the fallback is the same model again.
    Name *and* provider, because the same model served by two hosts is two
    models for this purpose -- which is the useful case, not a corner one.
    But "in use" is per role, not per house: a local model that is `everyday`
    still rescues every hosted role when the internet is down, and that is
    the rescue a household actually needs. Refused only when every role names
    it, because then it rescues nobody.

    A fallback on another provider used to be refused here, and that refusal
    was right for the code as it stood: the swap replaced `kw["model"]` inside
    the failing provider's own client, so a name meant for somewhere else was a
    guaranteed 404 on top of an outage. `base.py` now routes such an entry
    through that provider's own client, so the refusal is gone.

    It should be gone, because the same-provider rule could not rescue the
    failure people actually have. It was built for one dead model behind a
    healthy gateway -- real, and what happened on 2026-08-23 -- but a provider
    that is *down* takes every model on it, and a second name on the same key
    is then a second identical failure. A household serving one model from one
    local engine has the sharpest version: there is no same-provider rescue to
    name at all.

    So what is left here is a warning, and it points the opposite way from the
    old rule: a role whose hosted rescues are all on its own provider's account
    has none when that account runs out of credit or the provider goes down.
    """
    models = ((cfg.get("assistant") or {}).get("models") or {})
    # One name, or an ordered list of them. A list is the shape that survives a
    # provider going down rather than one model on it: the house's roles now
    # sit on two local engines and a gateway, and a single rescue shares its
    # fate with whichever of the three it lives on. nanobot has taken a list
    # here since 2026-08-30 (`model_fallback` in its schema); this is the
    # config finally being able to say it.
    raw = models.get("fallback")
    entries = [str(v).strip() for v in (raw if isinstance(raw, list) else [raw])
               if str(v or "").strip()]
    if not entries:
        return
    for value in entries:
        _check_one_fallback(value, entries, models)
    for account, roles in rescues_on_own_account(models, entries).items():
        local = any(is_local_provider(split_model(v)[1]) for v in entries)
        out.warn(
            f"{', '.join(roles)}: every hosted rescue in assistant.models.fallback "
            f"is on {PROVIDER_LABEL.get(account, account)}, the account "
            f"{'these roles' if len(roles) > 1 else 'this role'} already "
            f"{'run' if len(roles) > 1 else 'runs'} on. When it runs out of credit or "
            f"goes down, "
            + ("only the model on this machine is left."
               if local else "nothing answers.")
            + " Name a rescue on another provider.")


# How a warning names an account: as `assistant.models` writes it, or in words
# for OpenCode Zen, which it writes with no prefix.
PROVIDER_LABEL = {provider: prefix for prefix, provider in MODEL_PROVIDERS.items()}
PROVIDER_LABEL["custom"] = "OpenCode Zen"


def rescues_on_own_account(models: dict, entries: list) -> dict[str, list[str]]:
    """{provider: roles} for the hosted roles whose hosted rescues all sit on
    the provider the role itself runs on. Only roles that take the chain: not
    vision or the image slots, nor the titler and Paperless, nor private."""
    rescues = {p for p in (split_model(v)[1] for v in entries) if not is_local_provider(p)}
    found: dict[str, list[str]] = {}
    for role, value in sorted(models.items()):
        if (role in ("fallback", "vision", "private", *DIRECT_ROLES)
                or role.startswith("image_") or not str(value or "").strip()):
            continue
        account = split_model(str(value))[1]
        if not is_local_provider(account) and rescues == {account}:
            found.setdefault(account, []).append(role)
    return found


def _check_one_fallback(value: str, entries: list, models: dict) -> None:
    """One entry of the fallback chain, against every role and its siblings."""
    name, provider = split_model(value)
    if entries.count(value) > 1:
        raise DeployError(
            f"assistant.models.fallback names {value!r} twice.\n    The "
            f"second attempt is the first one again; drop it."
        )
    # `vision` and the `image_*` slots are excluded because none of them is on
    # the rescue path. Vision is selected per call for a photo and is the one
    # role routinely pointed at a local model; the image slots are generation,
    # a different API on a different provider entirely. Counting them made the
    # stranded-role warning name `image_high` and `image_normal` as things that
    # "will have no rescue", which is true of every household and means
    # nothing -- a warning that always fires is one people learn to scroll past.
    roles = {role: split_model(v) for role, v in models.items()
             if role not in ("fallback", "vision", "titles", "documents")
             and not role.startswith("image_")
             and str(v or "").strip()}
    same = [role for role, (n, p) in roles.items() if (n, p) == (name, provider)]
    # A fallback some roles already name still rescues the rest. Since
    # 2026-09-10 the house's everyday model IS the local one, and the same
    # local model is the only thing that keeps `powerful`, `programmer` and
    # the specialists answering when the internet does not. Refusing it here
    # would leave those roles with no offline rescue at all, to protect a
    # second attempt on the everyday route that costs nothing. So the refusal
    # is kept only for the entry that rescues nobody: every role names it.
    if same and len(same) == len(roles):
        raise DeployError(
            f"assistant.models.fallback is {value!r}, which is already "
            f"every role in assistant.models.\n    A fallback that is the "
            f"model it rescues is a second attempt at what just failed. "
            f"Choose a model no other role names."
        )


STT_ENGINES = ("whisper", "parakeet")
# NVIDIA's model card for Parakeet-TDT-0.6B-v3.
PARAKEET_LANGUAGES = frozenset(
    "bg hr cs da nl en et fi fr de el hu it lv lt mt pl pt ro sk sl es sv ru uk".split())


def check_stt_engine(cfg: dict) -> None:
    """`services.faster-whisper.engine` is a directory name: compose builds
    `./<engine>`. Checked here, before a deploy removes the running container,
    because a value with no directory behind it (`Parakeet`, a trailing space)
    otherwise leaves the house with no speech to text until somebody notices."""
    conf = (cfg.get("services") or {}).get("faster-whisper")
    # A service that is off is not deployed, and a stale setting in its block
    # must not refuse deploys of everything else.
    if not isinstance(conf, dict) or not conf.get("enabled", True):
        return
    engine = conf.get("engine", "whisper")
    if engine not in STT_ENGINES:
        raise SystemExit(f"services.faster-whisper.engine is {engine!r}: "
                         f"one of {', '.join(STT_ENGINES)}")
    # Parakeet-TDT-0.6B-v3 hears 25 European languages and cannot be told which
    # one: the `language` every caller sends is ignored. A household speaking
    # anything else gets confident text in some other language, with a 200.
    # Every member's language too: the portal sends each phone's own.
    if engine != "parakeet":
        return
    wanted = [("locale.default", (cfg.get("locale") or {}).get("default") or "en")]
    wanted += [(f"members {m.get('id', '?')}", m.get("locale"))
               for m in (cfg.get("members") or []) if isinstance(m, dict) and m.get("locale")]
    for where, loc in wanted:
        lang = str(loc).strip().lower().replace("_", "-").split("-")[0]
        if lang not in PARAKEET_LANGUAGES:
            raise SystemExit(f"services.faster-whisper.engine is parakeet, which does not hear "
                             f"{lang!r} ({where}). Use engine: whisper.")


def whisper_gpu_device(cfg: dict) -> str:
    """NVIDIA_VISIBLE_DEVICES for the speech-to-text container.

    `void` under parakeet: it runs on the CPU, and on a host whose Docker
    default runtime is nvidia a container that names a card it cannot have --
    a broken driver, a card taken out -- never starts. That is the very host a
    household moves to parakeet on."""
    conf = (cfg.get("services") or {}).get("faster-whisper") or {}
    if conf.get("engine") == "parakeet":
        return "void"
    return str(conf.get("gpu_device", "all"))


def clip_review(cfg: dict, endpoints: dict, local_url: str) -> tuple[str, str]:
    """(model, server) the camera wall reviews clips with.

    The vision role's, unless `services.home-cameras.review_model` names
    another. The two jobs want different things: the reviewer answers a fixed
    JSON question about a dozen frames, where a small model that names the kind
    of clip right is all it takes, while the assistant's pictures are receipts,
    whiteboards and questions in the household's language. Measured 2026-12-19
    on this house's clips: LFM2.5-VL 3B named 11 of 12 and was 2.4 times
    faster than Qwen3-VL 4B, and refused 14 of 15 camera stills it was asked
    to describe.

    The review model is sent to the server its own prefix names, so it does
    not have to sit beside the vision role's, and moving that role elsewhere
    does not break it. The reviewer speaks Ollama's native API, so the prefix
    must be one of this house's Ollama servers; anything else is refused here
    rather than answered 404 under every recording. Only while the camera wall
    is on: a stale setting in a service that is off must not refuse deploys of
    everything else.
    """
    vision = ((cfg.get("assistant") or {}).get("models") or {}).get("vision", "")
    default = (split_model(vision)[0], _vision_url(cfg, endpoints, local_url))
    conf = (cfg.get("services") or {}).get("home-cameras")
    if not isinstance(conf, dict) or not conf.get("enabled", True):
        return default
    own = str(conf.get("review_model") or "").strip()
    if not own:
        return default
    model, provider = split_model(own)
    if not ollama_instances.is_local_provider(provider) or provider not in endpoints:
        raise SystemExit(
            f"services.home-cameras.review_model is {own!r}: the reviewer speaks Ollama, so "
            f"name a model on one of this house's Ollama servers, e.g. ollama-vision:<model>")
    return model, endpoints[provider][0]


def role_is_local(cfg: dict, role: str) -> str:
    """"1" when the role's model runs on this machine, else ""."""
    model = ((cfg.get("assistant") or {}).get("models") or {}).get(role, "")
    return "1" if model and is_local_provider(split_model(model)[1]) else ""


def notif_judge_all(cfg: dict) -> str:
    """"1" when the notifications role runs on this machine, else "" (see derive)."""
    return role_is_local(cfg, "notifications")


def derive(cfg: dict, secrets: dict) -> dict:
    """Config plus the values the manifest interpolates but nobody types.

    `interpolate` walks the config literally, so anything the manifest wants to
    write as `{derived.x}` has to be in it by the time a unit is read.

    Every endpoint is exported whether or not a model names it, and the ones
    that are off get an empty string rather than being absent: nanobot reads
    its whole config for `${VAR}` and refuses to start on an *unset* reference,
    so a missing name is a container that never comes up.
    """
    add_container_addresses(cfg)
    fill_blank_dns_names(cfg)
    # Raises, naming the plugin, on a mount it cannot carry: dropped here, the
    # deploy would go green with a route nobody can reach.
    mounts = plugin_mounts(cfg)
    alias_alfred_mcp_port(cfg)
    endpoints = ollama_endpoints(cfg, secrets)
    check_models_reachable(cfg, enabled_providers(cfg, secrets, endpoints))
    check_fallback_model(cfg)
    check_direct_models(cfg)
    check_stt_engine(cfg)

    local_url, local_key = endpoints.get("ollama", ("", "ollama"))
    # The two models on the Models page that nanobot never reads. Resolved to
    # a URL and key here because their consumers take exactly that: the
    # portal's titler (CHAT_TITLE_MODEL/URL/KEY, on the host's network) and
    # Paperless's AI (PAPERLESS_AI_LLM_*). Blank, or a
    # provider that is off, exports empty strings, and each compose file's
    # `:-` default then keeps what that service did before.
    _models = (cfg.get("assistant") or {}).get("models") or {}
    title_name, title_base, title_key = model_endpoint(
        cfg, secrets, str(_models.get("titles") or ""), host_network=True)
    docs_name, docs_base, docs_key = model_endpoint(
        cfg, secrets, str(_models.get("documents") or ""))
    # `assistant.models.vision`, for the portal's Studio: storyboard frames are
    # looked at by the house's own vision model, called directly (home-core
    # is on the host's network).
    vision_name, vision_base, vision_key = model_endpoint(
        cfg, secrets, str(_models.get("vision") or ""), host_network=True)
    # A household's own Ollama gets Paperless's Ollama client: structured JSON
    # with thinking off, against the server's root. Anything else is Paperless's
    # OpenAI-compatible client, which answers through a tool call -- a model
    # that cannot call tools (minicpm-v could not) never answers there at all.
    docs_provider = split_model(str(_models.get("documents") or ""))[1]
    docs_native = ollama_instances.is_local_provider(docs_provider)
    # `services.home-paperless.embeddings`: what Paperless indexes documents
    # with. Without it the model classifying a document never sees the
    # household's own tags, types and correspondents and invents new names for
    # everything -- measured 2026-09-12: ~60 invented names across 21
    # documents, one match with the existing taxonomy. Only meaningful while
    # the AI is on at all.
    emb_value = str(((cfg.get("services") or {}).get("home-paperless") or {})
                    .get("embeddings") or "")
    emb_name, emb_base, _emb_key = model_endpoint(cfg, secrets, emb_value)
    emb_provider = split_model(emb_value)[1]
    emb_native = ollama_instances.is_local_provider(emb_provider)
    if emb_base and not emb_native and emb_provider != docs_provider:
        # Paperless sends the documents model's key with an OpenAI-compatible
        # embedding request; it has no key of its own for embeddings.
        raise DeployError(
            f"services.home-paperless.embeddings is {emb_value!r}, on another "
            f"hosted provider than assistant.models.documents.\n"
            f"    Paperless has one API key for both. Use a local Ollama model "
            f"or the documents model's provider.")
    emb_on = bool(emb_base and docs_base)
    # `services.home-core.search_embeddings`: what the portal reads kept
    # WhatsApp messages and email with, to find a topic said in other words.
    # Unset, Paperless's own local model serves both. Never a hosted one: every
    # private message of the house goes through it.
    search_value = str(((cfg.get("services") or {}).get("home-core") or {})
                       .get("search_embeddings") or "")
    if search_value and not ollama_instances.is_local_provider(split_model(search_value)[1]):
        raise DeployError(
            f"services.home-core.search_embeddings is {search_value!r}, a hosted "
            f"model.\n    It would be sent every WhatsApp message and email the "
            f"house keeps. Name a model on the household's own Ollama.")
    if not search_value and emb_native:
        search_value = emb_value
    search_name, search_base, _search_key = model_endpoint(cfg, secrets, search_value, host_network=True)
    cloud_url, cloud_key = endpoints.get("ollama_cloud", ("", ""))
    compat_url, compat_key = openai_compatible_endpoint(cfg, secrets)
    # Called for its validation as much as its value: a `cloud.opencode` that
    # is switched on with nobody to serve is a Programmer space that fails at
    # the first question somebody asks it, and this turns that into a refused
    # deploy while somebody is looking.
    opencode_url = opencode_servers(cfg)
    budget = ((cfg.get("assistant") or {}).get("spend_budget") or {})
    cfg["derived"] = {
        "whisper_gpu_device": whisper_gpu_device(cfg),
        # What the household has decided it wants to spend, per trailing
        # window, in dollars. Derived rather than interpolated straight out of
        # the config because `interpolate` hard-fails on a key that is not
        # there, and this block is new: every install that predates it would
        # stop deploying over a setting it has never been offered.
        #
        # Empty is the default and it means "no ceiling", which is the honest
        # default for a pay-as-you-go endpoint. OpenCode Zen publishes no
        # allowance to compare against -- the $12/$30/$60 the stats page used
        # to draw were the flat Go plan's ceilings, and carrying them over
        # would have the page keep citing a plan this stack no longer uses.
        # A number here is the household's own budget and nobody else's, which
        # is the same reason `dns:` ships empty.
        "usage_budget_5h": str(budget.get("per_5h") or ""),
        "usage_budget_week": str(budget.get("per_week") or ""),
        "usage_budget_month": str(budget.get("per_month") or ""),
        # A month's assistant spend per person (household decision, 2026-12-06):
        # past `soft_usd` the person and the admins are warned, past `hard_usd`
        # the person's own messages wait until an admin approves. Empty is no
        # limit, the default, for the reason the budget above is empty.
        "spend_soft_usd": str(((cfg.get("assistant") or {}).get("spend_limit") or {}).get("soft_usd") or ""),
        "spend_hard_usd": str(((cfg.get("assistant") or {}).get("spend_limit") or {}).get("hard_usd") or ""),
        # The house assistant's own spend: it has no member login, so it
        # reports and asks for its budget with a service token, as `house`.
        "usage_token_house": (
            derive_service_token(secrets["PROXY_SHARED_SECRET"], "nanobot-house")
            if secrets.get("PROXY_SHARED_SECRET") else ""),
        # Where a service's tree is rsynced. Exposed because the admin unit has
        # to mount it at the same path inside its container as out: it writes a
        # tree here and compose then bind-mounts paths out of it, and compose
        # resolves those against the host. Same string on both sides or the
        # deploy writes one directory and the container mounts another.
        "deploy_root": os.environ.get("HOME_STACK_DEPLOY_ROOT")
                       or os.path.expanduser("~/.local/share/home-stack"),
        # Who the admin container runs as, and which group reaches the docker
        # socket. Read from the deploying account rather than configured: the
        # point is that the container is *this* user, so anything it writes is
        # owned the same way a deploy from this shell would own it.
        # Who lives here, for the portal. It keys folders, chore editing and
        # the adult-only pages on the *login* id, and only users.json knows
        # which login is which member -- so these three say what a member is
        # and the portal joins them. Written down in app.py before this, as
        # five login ids from one household.
        "members": ",".join(
            str(m.get("id") or "").strip() for m in (cfg.get("members") or [])
            if str(m.get("id") or "").strip()),
        "admin_members": ",".join(
            str(m.get("id") or "").strip() for m in (cfg.get("members") or [])
            if str(m.get("id") or "").strip() and m.get("admin")),
        "member_folders": member_share_folders(cfg),
        # Who signs in as whom, and which of them are parents. Generic facts
        # about the household, exported so a household's own service can be
        # told them instead of carrying a copy.
        # The hub as a browser can reach it. `hosts.hub.address` is 127.0.0.1
        # on a single-box install, which is correct for a container dialling
        # the host and useless in a link somebody taps on a phone -- and a
        # plugin's `tiles:` are links. The core's own tiles already go through
        # browsable_address(); this is how a household's can.
        "hub_address": browsable_address(cfg, "hub"),
        # Where the household's file share actually is.
        #
        # This used to be `hosts.storage`, and that conflated two things: the
        # `storage` *role* says which machine a service is deployed onto, and
        # the share is a resource that may be on a machine this stack does not
        # deploy to at all. On the house this was extracted from they are
        # different boxes -- paperless runs on the hub and the share is on
        # another NAS -- so pointing every consumer at the role sent them to a
        # partial copy: the per-member folders were there, `finanzas/` was not,
        # and the finance dashboard answered "no months" for everybody rather
        # than failing.
        #
        # Unset, it is the storage role, which is what every existing install
        # meant by it.
        "share_host": (str((cfg.get("share") or {}).get("host") or "").strip()
                       or str(((cfg.get("hosts") or {}).get("storage") or {})
                              .get("address") or "127.0.0.1")),
        "share_host_from_container": (
            str((cfg.get("share") or {}).get("host") or "").strip()
            or (((cfg.get("hosts") or {}).get("storage") or {})
                .get("from_container")
                or str(((cfg.get("hosts") or {}).get("storage") or {})
                       .get("address") or "127.0.0.1"))),
        # Where the voice gateway finds services/audio-cpp, and **empty unless
        # that service is switched on**. The gateway offers the engine only
        # when this is set, so an address here for a container nobody started
        # would put a choice in the dropdown that fails when taken -- the same
        # rule QWEN_TTS_URL follows next to it. `_synthesize_audiocpp` raises
        # NotConfigured on empty, which is deliberately not a fallback: "no
        # audio.cpp" and "audio.cpp is restarting" are opposite problems.
        #
        # **The host-facing address and the published port, not
        # `http://audio-cpp:8080`.** That was the first answer here and it is
        # the right one for a bridge-networked caller -- which the voice
        # gateway is not: it runs `network_mode: host`, where a container name
        # does not resolve at all. The symptom is worth recognising, because it
        # is not the one an empty value gives: the roster stops saying "not
        # configured" and starts saying "not responding: Cannot connect to host
        # audio-cpp", which reads like the service being down rather than the
        # address being unreachable from this particular caller.
        #
        # Same two-right-answers problem as `ollama_url_host` above, solved the
        # same way. If a bridge-networked caller ever needs this, it gets a
        # second derived name rather than this one changing shape.
        "audiocpp_url": _audiocpp_url(cfg),
        # Alfred's voice, with defaults, because these keys arrived after the
        # config file did. `piper` is the safe engine to fall back on: it is
        # inside the gateway's own image, so it is the one choice that cannot
        # be unavailable. An empty voice means the engine's own default.
        "tts_engine": (str(((cfg.get("services") or {}).get("home-voice") or {})
                           .get("tts_engine") or "piper")),
        "tts_voice": (str(((cfg.get("services") or {}).get("home-voice") or {})
                          .get("tts_voice") or "")),
        # Which audio.cpp package speaks. A package is a file and a voice is a
        # style inside it; both are settings and neither substitutes for the
        # other. Falls back to the first package the service serves, so a
        # household that never chose one still gets something that exists.
        "tts_model": _audiocpp_model(cfg),
        # The package lists, with defaults. A config that never named them --
        # or one the admin page emptied by removing the last of a kind --
        # still deploys, because a speech runtime with no ASR is a container
        # that starts and refuses half its requests, and that is a worse
        # answer than a default.
        "tts_packages": _audiocpp_list(cfg, "tts_packages", "supertonic_3_q8_0"),
        "asr_packages": _audiocpp_list(cfg, "asr_packages", "qwen3_asr_0_6b_q8_0"),
        "member_logins": member_logins(cfg),
        # Which language each person reads the portal in. See member_locales().
        "member_locales": member_locales(cfg),
        # Who each login is and whether they are an admin. See member_people().
        "member_people": member_people(cfg),
        # What Paperless reads a scan as. See ocr_language().
        "ocr_language": ocr_language(cfg),
        # The languages this house ships, as the portal's own env expects them:
        # a comma list. `locale.available` is a YAML list, and interpolating one
        # straight in gives `['en', 'es']`, which the portal would split on the
        # comma into `['en'` and `'es']` and match nothing.
        "locales_available": ",".join(
            str(x).strip() for x in ((cfg.get("locale") or {}).get("available") or [])
            if str(x).strip()),
        "admin_logins": admin_logins(cfg),
        # ntfy's own base-url -- what it stamps into the attachment and click
        # links it *delivers*, which open on the phones the notifications
        # arrive on. It was `{dns.ntfy}`, a second place to say where ntfy is
        # when `cloud.notifications` already says it, and on this house it was
        # a name nothing resolved: every link ntfy handed out was unopenable.
        # An address needs no DNS at all, which is the whole point for a link
        # somebody taps on a phone.
        "ntfy_self_url": (
            f"http://{browsable_address(cfg, 'hub')}:"
            f"{((cfg.get('services') or {}).get('ntfy') or {}).get('port', 21031)}"),
        # What n8n stamps into the webhook URLs it hands out -- addresses you
        # paste into whatever is going to call them, from wherever that is.
        # Same reasoning as ntfy's: a name only this machine resolves is not
        # an address you can give away, and the literal that was there pointed
        # at a subnet the house left behind.
        "n8n_self_url": (
            f"http://{browsable_address(cfg, 'hub')}:"
            f"{((cfg.get('services') or {}).get('n8n') or {}).get('port', 21061)}"),
        "n8n_self_host": browsable_address(cfg, "hub"),
        "ntfy_url": notification_urls(cfg)[0],
        "ntfy_url_from_container": notification_urls(cfg)[1],
        "deploy_uid": str(os.getuid()),
        "deploy_gid": str(os.getgid()),
        "docker_gid": docker_socket_gid(),
        "openai_compatible_url": compat_url,
        # Never empty, for the reason above: nanobot refuses to start on an
        # unset ${VAR}, so a switched-off provider gets a placeholder that
        # cannot authenticate rather than nothing.
        "openai_compatible_api_key": compat_key or "disabled",
        # Never empty either: the assistants' config names the provider only
        # when it is set, but compose exports the variable to every one.
        # The Programmer's local model's key, for the Private chat when it is
        # lent there (`programmer-local:`); a placeholder otherwise, so no
        # assistant holds a key it has no use for.
        "programmer_local_api_key": (
            derive_programmer_local_key(secrets["PROXY_SHARED_SECRET"].strip())
            if programmer_local_roles(cfg)
            and opencode_fallback(cfg) and (secrets.get("PROXY_SHARED_SECRET") or "").strip()
            else "disabled"),
        "everyday_local_api_key": (derive_everyday_local_key(secrets["PROXY_SHARED_SECRET"].strip())
                                   if everyday_local(cfg) and (secrets.get("PROXY_SHARED_SECRET") or "").strip()
                                   else "disabled"),
        # The second ollama, for everything that looks at an image: the
        # assistant's vision role, the camera clip reviewer and Paperless's
        # built-in AI. It exists because OLLAMA_NUM_PARALLEL and
        # OLLAMA_CONTEXT_LENGTH are server-global, so one endpoint cannot give
        # the text roles several small fast slots and image work a slot with a
        # window of its own.
        #
        # Falls back to the main ollama when it is switched off, rather than to
        # an empty string. Three services read this, and their compose files
        # default only on an *absent* name -- an empty one would reach them as
        # an empty endpoint and fail at the first image instead of quietly
        # doing what they did before.
        # The text instance's window, so a consumer that names a window of its
        # own (describe_image on the native endpoint) names *that* one. Ollama
        # reloads a model whose requested context differs from the one it
        # holds: asking the 65536 server for 8192 would reload gemma on every
        # image and evict the assistants' resident slots. Empty when the
        # config does not say, and the consumer keeps its own default.
        "ollama_local_context": ollama_context(cfg, "ollama"),
        # Where the vision role's model is served: the camera wall's clip
        # reviewer (CLIP_REVIEW_MODEL is that model) and nanobot's vision
        # block call it here. A setup (`ollama-media:`) is its own server,
        # and a reviewer sent to the main one would load the model there too.
        "ollama_vision_url": _vision_url(cfg, endpoints, local_url),
        # Where `opencode serve` listens, for HomeCore -- which is the
        # only consumer, because the Programmer space is the only thing
        # that talks to it. Empty when the household has not switched it
        # on, and empty is the honest value: the compose default beside it
        # must stay a working address, per the env-contract rule that an
        # export must never be shorter than the fallback it replaces.
        #
        # No key travels with it. opencode authenticates itself from its
        # own auth.json on the host; see opencode_servers().
        # `<member>=<url>` pairs, for HomeCore -- the only consumer, because
        # the Programmer space is the only thing that talks to opencode. Empty
        # when the household has not switched it on, and empty is the honest
        # value: the space then falls back to the assistant.
        #
        # No credential travels with it. opencode authenticates itself from its
        # own auth.json, and the token that opens each member's bridge is
        # written into that member's own opencode config.
        # `v1` or `v2`. Validated rather than passed through: a typo here
        # would silently mean v1, and the difference is visible to whoever
        # is typing -- v2 answers in one piece where v1 streams.
        "opencode_api": opencode_api(cfg),
        # `home/<model>`: the Programmer's local fallback, as opencode names it.
        "opencode_fallback": (lambda fb: f"{fb['provider']}/{fb['model']}" if fb else "")(
            opencode_fallback(cfg) if opencode_servers(cfg) else {}),
        # The local model first and Go when it fails, rather than the other way.
        "opencode_local_first": "1" if (opencode_servers(cfg) and
                                        opencode_fallback(cfg).get("first")) else "",
        "opencode_servers": ",".join(
            f"{m}={u}" for m, u in sorted(opencode_url.items())),
        # Which harness the local model's turns run on, and where each
        # member's omp-serve is (empty unless the harness is omp).
        "programmer_local_harness": (opencode_fallback(cfg).get("harness", "opencode")
                                     if opencode_servers(cfg) and opencode_fallback(cfg)
                                     else ""),
        "omp_servers": ",".join(f"{m}={u}" for m, u in sorted(omp_servers(cfg).items())),
        # Set when the Programmer's cloud turns run on omp too (see omp_cloud_model).
        "programmer_cloud_omp_model": omp_cloud_model(cfg) if omp_servers(cfg) else "",
        # Who writes code themselves; the portal words the Programmer's
        # instructions and its buttons for them (members[].codes).
        "programmer_coders": ",".join(programmer_coders(cfg)),
        "programmer_omp_only": "1" if programmer_omp_only(cfg) else "",
        # The bare name of `assistant.models.vision`, for consumers that talk
        # to Ollama directly rather than through nanobot. `split_model` strips
        # the `ollama:` prefix; the provider is not carried because the only
        # consumer today is the camera reviewer, which has one endpoint.
        #
        # Empty when the household names no vision model, and the compose
        # default must therefore still be a working one -- an export that
        # beats a correct fallback with an empty string is the bug the env
        # contract section of CLAUDE.md is about.
        "vision_model": split_model(
            ((cfg.get("assistant") or {}).get("models") or {}).get("vision", ""))[0],
        # The camera reviewer's own model, when the household gives it one
        # (`services.home-cameras.review_model`); the vision role's otherwise.
        "clip_review_model": clip_review(cfg, endpoints, local_url)[0],
        # And the server it is asked on: the one its own prefix names.
        "clip_review_url": clip_review(cfg, endpoints, local_url)[1],
        # Whether the notifications role runs on this machine. Then every
        # notification from an allowed app is Alfred's to judge: a turn costs
        # card time, not money. Hosted, the portal keeps its rule-word filter
        # and asks the house's small model first (_notif_screen_then_deliver),
        # because a paid turn for every notification is ~$48 a month of
        # SILENCE (test_notif_filter.py has the measurement).
        "notif_judge_all": notif_judge_all(cfg),
        # HomeCore screens notifications and WhatsApp stretches with the
        # titler's model only when it is local: a screen runs on everything,
        # and on a hosted model it would cost what it exists to save -- and
        # send other people's messages out of the house.
        "title_local": role_is_local(cfg, "titles"),
        # `assistant.models.titles`, for home-core. The URL is the full chat
        # completions endpoint because that is what the titler POSTs to.
        "title_model": title_name if title_base else "",
        "title_url": f"{title_base}/chat/completions" if title_base else "",
        "title_key": title_key if title_base else "",
        "search_model": search_name if search_base else "",
        "search_url": search_base.removesuffix("/v1"),
        "studio_vision_model": vision_name if vision_base else "",
        "studio_vision_url": f"{vision_base}/chat/completions" if vision_base else "",
        "studio_vision_key": vision_key if vision_base else "",
        # The portal looks at WhatsApp pictures with it only when it is local.
        "vision_local": role_is_local(cfg, "vision"),
        # `assistant.models.documents`, for Paperless's AI -- under the names
        # Paperless 3.x reads (PAPERLESS_AI_LLM_*). The stack exported
        # PAPERLESS_AI_MODEL/ENDPOINT/API_KEY/PROVIDER until 2026-09-12, which
        # nothing reads, so the AI was never configured and never switched on.
        # On exactly when a model is chosen; blank turns it off.
        "paperless_enabled": "true" if docs_base else "false",
        # `services.immich.url`: an Immich the household already runs, for the
        # assistants' immich skill. Empty unless switched on -- this stack
        # never installs one, so there is no address to fall back to.
        "immich_url": immich_url(cfg),
        "paperless_backend": ("ollama" if docs_native else "openai-like") if docs_base else "",
        "paperless_model": docs_name if docs_base else "",
        "paperless_endpoint": (docs_base[:-len("/v1")]
                               if docs_native and docs_base.endswith("/v1") else docs_base),
        "paperless_key": docs_key if docs_base else "",
        # Only a local Ollama needs it, and only if the config says it; see
        # ollama_context(). Empty keeps Paperless's own 8192.
        "paperless_context": ollama_context(cfg, docs_provider) if docs_base and docs_native else "",
        # What its suggestions are written in. Empty falls back to each user's
        # UI language, which for a document nobody has opened yet is nobody's.
        "paperless_output_language": str((cfg.get("locale") or {}).get("default") or ""),
        # The index. Empty means absent: the unit lists all three under
        # `env_omit_empty`, because Paperless refuses to start on an empty
        # embedding backend.
        "paperless_embedding_backend": ("ollama" if emb_native else "openai-like") if emb_on else "",
        "paperless_embedding_model": emb_name if emb_on else "",
        "paperless_embedding_endpoint": (emb_base[:-len("/v1")]
                                         if emb_on and emb_native and emb_base.endswith("/v1")
                                         else (emb_base if emb_on else "")),
        # Whether the camera wall reviews its clips at all, as the literal the
        # reviewer parses rather than as a YAML bool.
        #
        # `interpolate()` renders a value with `str()`, so `false` arrives as
        # the string "False" -- and clip_review.py asks `not in ('0', 'false',
        # '')`, which "False" is not. The switch would have read as ON, which
        # is the direction that costs a card the household had just freed.
        #
        # Default on: a household that has never heard of this setting keeps
        # the reviewer it already had. Off means keep, never purge -- see the
        # `REVIEW_ENABLED` branch in clip_review.py.
        "clip_review_enabled": (
            "0" if ((cfg.get("services") or {}).get("home-cameras") or {})
            .get("clip_review", True) is False else "1"),
        # A token per reporting container, matching `_service_token()` in
        # HomeCore. Empty when the household has no master secret, which
        # switches the reporting off rather than sending an empty header --
        # the receiving end refuses those, so an unconfigured install records
        # nothing instead of recording it as an anonymous caller.
        "usage_token_voice": (
            derive_service_token(secrets["PROXY_SHARED_SECRET"], "voice-gateway")
            if secrets.get("PROXY_SHARED_SECRET") else ""),
        # The devices service, as the assistants reach it, and the token its
        # MCP endpoint takes. Both empty while it is off: the MCP entry is
        # removed then (`disable_mcp`), and an empty value is visibly nothing.
        # host.docker.internal because the service runs on host networking
        # (UDP discovery) and the assistants on a bridge; their compose files
        # map that name to the host gateway.
        "home_devices_url": (
            f"http://host.docker.internal:{(cfg.get('services') or {}).get('home-devices', {}).get('port')}"
            if (cfg.get("services") or {}).get("home-devices", {}).get("enabled")
            and isinstance((cfg.get("services") or {}).get("home-devices", {}).get("port"), int) else ""),
        # Networks a WiZ broadcast cannot reach (behind another router), swept
        # host by host. Empty is the common case: one flat network.
        "home_devices_wiz_subnets": str(
            ((cfg.get("services") or {}).get("home-devices") or {}).get("wiz_subnets") or "").strip(),
        # Whether a device a scan finds waits for someone to accept it (`new`,
        # the default) or is usable at once (`all`). Anything else reads as the
        # default: a typo keeps the inbox rather than emptying it.
        "home_devices_accept": (
            "all" if str(((cfg.get("services") or {}).get("home-devices") or {}).get("accept")
                         or "").strip().lower() == "all" else "new"),
        "home_devices_token": (
            derive_service_token(secrets["PROXY_SHARED_SECRET"], "home-devices")
            if secrets.get("PROXY_SHARED_SECRET") else ""),
        "usage_token_cameras": (
            derive_service_token(secrets["PROXY_SHARED_SECRET"], "home-cameras")
            if secrets.get("PROXY_SHARED_SECRET") else ""),
        # The Studio's address for the portal, or empty while it is off or
        # has no name: an empty one hides the page and its menu entry, where an
        # address that answers nothing would offer a studio that is not there.
        "studio_url": studio_url(cfg),
        # The goals board. Loopback: it only answers on the portal's machine.
        "tracker_url": (f"http://127.0.0.1:{cfg['services']['tracker'].get('port', 21036)}"
                        if ((cfg.get("services") or {}).get("tracker") or {}).get("enabled") else ""),
        "tracker_secret": (derive_service_token(secrets["PROXY_SHARED_SECRET"], "tracker")
                           if secrets.get("PROXY_SHARED_SECRET") else ""),
        # The git server, the same way: loopback, one account, the portal's.
        "git_server_url": (f"http://127.0.0.1:{cfg['services']['git-server'].get('port', 21037)}"
                           if ((cfg.get("services") or {}).get("git-server") or {}).get("enabled") else ""),
        "git_server_password": (derive_service_token(secrets["PROXY_SHARED_SECRET"], "git-server")
                                if secrets.get("PROXY_SHARED_SECRET") else ""),
        # Pages the household's plugins ask the portal to carry (`mounts:`):
        # in full for the portal, which forwards to them; without where they
        # answer for the proxies, which only route the prefix and gate it.
        "plugin_mounts": json.dumps(mounts, separators=(",", ":")),
        # Where the mail intake may hand a document (`documents:`).
        "plugin_documents": json.dumps(plugin_documents(cfg), separators=(",", ":")),
        "plugin_mounts_public": json.dumps(
            [{k: m[k] for k in ("path", "house_only", "writes", "cookies")} for m in mounts],
            separators=(",", ":")),
        # Whatever GPU exporter the household already runs, or empty. See the
        # note in the example config for why this stack does not ship one.
        "gpu_exporter_url": str(
            (cfg.get("site") or {}).get("gpu_exporter", "") or "").strip(),
        "ollama_url": local_url,
        "ollama_api_key": local_key,
        "ollama_cloud_url": cloud_url,
        # Never empty, for the reason above. A placeholder that cannot
        # authenticate is the honest value when the provider is switched off.
        "ollama_cloud_api_key": cloud_key or "disabled",
        "house_only_apps": house_only_apps(cfg),
        "home_networks": home_networks(cfg),
        **house_address_report(cfg),
        # For a consumer on host networking. See ollama_endpoints().
        "ollama_url_host": endpoints.get("ollama_host", ("", ""))[0],
    }
    return cfg


# What a *container* dials to reach a service on the host. Every role points at
# 127.0.0.1 on the default one-PC install, and inside a bridge-networked
# container that is the container itself -- so a URL built from `.address` is
# handed to the container as its own loopback and connects to nothing.
#
# Proved rather than reasoned about: from inside nanobot-user1 on a default
# install, `http://127.0.0.1:8010/skill` (Paperless) and
# `https://127.0.0.1:8443/api/tasks` (the portal) both answer "Connection
# refused", while the same request to `host.docker.internal` is reachable. It
# fails silently, because a skill that cannot reach its service just reports
# the service as down.
#
# `host.docker.internal` needs `extra_hosts: host.docker.internal:host-gateway`
# on the service that dials -- not on the unit, not on a neighbour, and not in
# a comment mentioning it. `loopback_reachability_problems` checks the parsed
# `extra_hosts:` of each service, and test_deploy.py asserts all three of those
# distinctions plus the shipped package as a whole.
#
# It also needs the service on the other end to be listening on something other
# than the host's own loopback. That is true of everything this package deploys
# (each publishes a port), and it is the one thing to check by hand for an
# Ollama you run yourself: stock `ollama serve` binds 127.0.0.1, so a container
# reaching the gateway address needs OLLAMA_HOST=0.0.0.0 set on it.
CONTAINER_GATEWAY = "host.docker.internal"
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


# Which portal apps a service is reachable through, for `house_only:`. Only
# services the portal actually proxies can be kept to the house -- everything
# else is reachable exactly as far as its port is published, which is a
# different question and a different setting.
# The Studio as well (2026-09-28): the household wants it on the wifi or the
# VPN only, like the cameras.
# And the lights, when a household plugin serves them (`smart-lights`, mounted
# by the portal at /luces): switches for the whole house are not a public page.
HOUSE_ONLY_APPS = {"home-cameras": "cameras", "home-studio": "studio", "smart-lights": "lights"}


# Which host each `dns:` name stands in front of, so a name left blank can fall
# back to that host's address. Names not listed fall back to the hub.
DNS_FALLBACK_HOST = {
    "cameras": "compute",
    "voice": "compute",
    # faster-whisper runs on `compute`, not the hub. Missing from this table,
    # a blank `dns.whisper` fell back to the hub's address -- so the portal and
    # the voice gateway posted their audio at a box with no transcriber on it,
    # and the admin page's DNS table told the household to point the name there
    # too.
    "whisper": "compute",
    "paperless": "storage",
}
# `ntfy` was here and is not a `dns:` name any more: where notifications go is
# `cloud.notifications`, and the one thing that needed an address -- the
# base-url ntfy stamps into the links it delivers -- takes the hub's address
# directly. Two places to say where ntfy is meant one of them was always
# capable of being wrong, and on the house this came from it was.

# And which service answers each one. A name is only a name -- nothing in this
# package resolves them -- so a row for a service the household does not run is
# a line somebody copies into their resolver for an address where nothing is
# listening.
#
# `ntfy` is the one that prompted this: switch `cloud.notifications.mode` to
# `external` and the ntfy service is not deployed at all, while the admin page
# went on offering a name for it beside the ones that work.
DNS_SERVICE = {
    "portal": "home-core",
    "chat": "home-core",
    # opencode's interface: served by home-core's Caddy, and the
    # handoff that authorises it is home-core's too.
    "code": "home-core",
    "cameras": "home-cameras",
    "mqtt": "mqtt",
    "paperless": "home-paperless",
    "assistant": "nanobot-house",
    "voice": "home-voice",
    "whisper": "faster-whisper",
}


def _own_addresses() -> set[str]:
    """Every address that means "this machine", loopback included."""
    own = set(_LOOPBACK)
    try:
        own.update(subprocess.run(["hostname", "-I"], capture_output=True,
                                  text=True, timeout=5).stdout.split())
    except Exception:  # noqa: BLE001 - a box without `hostname` still deploys
        pass
    return own


def check_dns_points_at_its_service(cfg: dict, manifest: dict) -> None:
    """A `dns:` name has to resolve to the machine that runs the service behind it.

    Every check this deployer had asked whether a value was *present*.
    `--check-contract` asks whether compose gets every variable, the health
    checks ask whether a container answers, the certificate check asks whether
    a name is served. None of them asks whether the name points at the right
    box, so a name that is real, resolvable and belonging to a different
    machine passes all of them.

    That is not hypothetical. `dns.assistant` was edited from `assistant.home`
    to `homeassistant.home` -- one word apart in a list containing both -- and
    the manifest exports `NANOBOT_HOST: "{dns.assistant}"`. HomeCore then
    looked for the assistant on the Home Assistant box, which has never run
    one. The deploy went green; the household got
    `Connection refused ... homeassistant.home:21301` on every message, six
    hours after the edit, because a container keeps the environment it was
    built with and nothing redeployed home-core until then.

    A name that does not resolve is a *warning*, not a failure. Plenty of
    households have no local DNS -- that is the whole reason `dns:` may be left
    empty -- and this also runs from inside the admin container, where `.home`
    names are NXDOMAIN. Refusing there would break deploying from the page.
    Resolving to the *wrong* machine is different: somebody wrote a name, it
    answers, and it answers about somewhere else.
    """
    dns = cfg.get("dns") or {}
    hosts = cfg.get("hosts") or {}
    site = cfg.get("services") or {}
    specs = manifest.get("services") or {}
    own = _own_addresses()

    for key, service in sorted(DNS_SERVICE.items()):
        name = str(dns.get(key) or "").strip()
        if not name:
            continue
        try:
            ipaddress.ip_address(name)
            continue          # fill_blank_dns_names writes addresses, not names
        except ValueError:
            pass
        svc_cfg = site.get(service) or {}
        if not svc_cfg.get("enabled", True):
            continue
        role = (specs.get(service) or {}).get("role") or svc_cfg.get("host")
        expected = str((hosts.get(role) or {}).get("address") or "").strip()
        if not expected:
            continue
        try:
            got = {info[4][0] for info in
                   socket.getaddrinfo(name, None, type=socket.SOCK_STREAM)}
        except (socket.gaierror, UnicodeError, OSError):
            out.warn(f"dns.{key} is {name!r}, which does not resolve here. "
                     f"{service} is reached by that name, so nothing will find "
                     f"it unless your resolver answers it.")
            continue
        # A role on loopback means "this machine", and the name for it will
        # resolve to the LAN address rather than to 127.0.0.1. Comparing the
        # literal would fail every correctly-configured single-PC install.
        wanted = own if (expected in _LOOPBACK or expected in own) else {expected}
        if got & wanted:
            continue
        raise DeployError(
            f"dns.{key} is {name!r}, which resolves to "
            f"{', '.join(sorted(got))} -- but {service} runs on "
            f"hosts.{role} ({expected}).\n"
            f"    Whatever is at that address, it is not this stack's "
            f"{service}, and every request sent to the name will go there.\n"
            f"    Point dns.{key} at the machine that runs {service}, or clear "
            f"it to use the address directly."
        )


def fill_blank_dns_names(cfg: dict) -> None:
    """Let every `dns:` name be left empty, or missing entirely.

    These are the names people type, and they only work if something on the
    network answers them -- a Pi-hole, a router that does local DNS, or a hosts
    file. Plenty of households have none of that, and for them the honest
    answer is an address, not a name that never resolves.

    So a blank name becomes the address of the host it stands in front of. The
    stack works either way: no internal URL in this package resolves a name,
    because a container retrying `getaddrinfo ENOTFOUND` forever looks exactly
    like the service being down. What a blank name costs is a nice URL, not a
    working house.
    """
    dns = cfg.setdefault("dns", {})
    if not isinstance(dns, dict):
        return
    hosts = cfg.get("hosts") or {}
    # Every name this deployer knows about, not only the ones the config
    # happens to list. A name added to the manifest after a household wrote its
    # config is *absent* rather than blank, and `interpolate()` raises on a path
    # the config has not got -- so `dns.whisper` stopped every existing install
    # from deploying the portal and the voice gateway, with an error about a key
    # their own config had no reason to carry. Filling it here is the same
    # answer CONFIG_DEFAULTS gives a new setting, said once for the whole block
    # rather than once per name somebody remembers to add.
    for key in DNS_SERVICE:
        dns.setdefault(key, "")
    for key, value in list(dns.items()):
        if str(value or "").strip():
            continue
        role = DNS_FALLBACK_HOST.get(key, "hub")
        host = hosts.get(role) or hosts.get("hub") or {}
        address = str(host.get("address") or "").strip()
        if address:
            dns[key] = address


def build_targets(cfg: dict, dry_run: bool = False) -> dict:
    """One Target per role this stack can reach.

    The roles under `hosts:`, plus `vps` -- which is not one of them. The VPS's
    address lives under `cloud.vps` because it is not a role a household
    assigns services to: it runs exactly one proxy and holds no application
    code. That is a good reason for it to be somewhere else in the config and
    no reason at all for it to be missing here.

    One copy, because there were two. The deployer built the vps target and
    backup.py did not, so a household with `cloud.vps.enabled` got
    `KeyError: 'vps'` out of `./home-stack backup` -- from the line collecting
    which roles are remote, before anything was copied.
    """
    targets = {role: Target(role, host_cfg, dry_run)
               for role, host_cfg in (cfg.get("hosts") or {}).items()}
    vps = (cfg.get("cloud", {}).get("vps") or {})
    if vps.get("enabled") and vps.get("host"):
        targets["vps"] = Target("vps", {"address": vps["host"],
                                        "user": vps.get("user") or "root"},
                                dry_run)
    return targets


def home_networks(cfg: dict) -> str:
    """`HOME_NETWORKS` for the VPS copy: which addresses count as inside.

    The Android app hard-codes the public URL, so it always reaches the public
    copy and can never be recognised the way a LAN browser is. What tells it
    apart is the VPN, and the proxy defaults to Tailscale's range on its own --
    so this is empty unless the household adds to it.

    Never the household's public address as a typed range: it breaks silently
    the day the ISP changes it. A household that wants its home wifi to count
    says `home_address_is_home` instead, and the address is learned from the
    house -- see house_address_report().

    Empty is not "nobody": the compose file carries the real default and an
    empty export falls through to it.
    """
    vps = ((cfg.get("cloud") or {}).get("vps") or {})
    nets = vps.get("home_networks") or []
    if isinstance(nets, str):
        nets = nets.split(",")
    return ",".join(str(n).strip() for n in nets if str(n).strip())


def house_address_report(cfg: dict) -> dict:
    """Whether the house's own public address counts as being at home, and
    where the copy at home reports it to.

    Off unless `cloud.vps.home_address_is_home` says so. On, the Android app
    shows the house-only apps on the home wifi without the VPN -- it dials the
    public name, so it reaches the VPS from the address the house goes out on.
    That is a household's choice to make knowingly: anybody on that wifi who can
    sign in is "at home", and behind CGNAT so is the neighbour's house.

    The address is never configured. The copy at home reports every few
    minutes, and the VPS records whichever public address the report arrived
    from (services/proxy/server/house_address.py) -- so an ISP renumbering the
    house is followed, and a house that stops reporting stops counting.

    It dials `cloud.vps.host` rather than the domain: inside the house the
    domain answers the house's own proxy, which is the split horizon working.
    """
    vps = ((cfg.get("cloud") or {}).get("vps") or {})
    on = bool(vps.get("enabled") and vps.get("home_address_is_home"))
    host = str(vps.get("host") or "").strip() if on else ""
    domain = str(vps.get("domain") or "").strip() if on else ""
    return {"house_address_is_home": "1" if on else "0",
            "house_beacon_address": host if host and domain else "",
            "house_beacon_name": domain if host and domain else ""}


def house_only_apps(cfg: dict) -> str:
    """The `HOUSE_ONLY_APPS` list, as the portal and the proxy read it.

    A service marked `house_only: true` is served only to a browser on the LAN
    or over the VPN -- the portal refuses the path and the public copy of the
    proxy does not route the prefix at all. Two gates on purpose: the outer one
    means the prefix is not served from a public host, and the inner one means
    it is still refused if anything ever reaches past it.

    Default true for the cameras, which is the behaviour this shipped with. A
    camera feed behind a login on a public host is not the boundary most people
    want, but it is the household's call, and saying so should not mean
    patching the portal.
    """
    services = cfg.get("services") or {}
    keys = []
    for service, app_key in sorted(HOUSE_ONLY_APPS.items()):
        conf = services.get(service) or {}
        if conf.get("house_only", True):
            keys.append(app_key)
    return ",".join(keys)


def add_container_addresses(cfg: dict) -> None:
    """Give every host role a `from_container` address beside its `address`.

    Two names because there are genuinely two answers. `address` is right for
    anything running on the host -- ssh, rsync, a verify `curl` -- and for a
    service on host networking. `from_container` is right for a bridge-networked
    container dialing out. When the address is not loopback they are the same
    string, which is why this is invisible on a split install.

    `setdefault`, like `apply_config_defaults`: the manifest interpolates
    `{hosts.<role>.from_container}` and the contract check names it in its own
    error message, so it reads like an ordinary site setting -- and a household
    whose containers must reach a role some other way (rootless Podman, a
    daemon without host-gateway, a fixed bridge address) can write one and have
    it survive the next deploy, instead of being silently overwritten.
    """
    for host in (cfg.get("hosts") or {}).values():
        if not isinstance(host, dict):
            continue
        address = str(host.get("address") or "").strip()
        if not address:
            # A role with no address at all is left alone on purpose. Writing
            # `from_container: ""` here would turn a missing setting into a URL
            # with no host in it -- `http://:8010` -- that `--check-contract`
            # calls fine and a container fails on at runtime. Left unset,
            # `interpolate` still refuses the deploy and names the role.
            # admin/app.py creates exactly this shape: it does
            # `hosts.setdefault(role, {})` for all three roles and only assigns
            # `address` when the form field was filled in.
            continue
        host.setdefault("from_container",
                        CONTAINER_GATEWAY if address in _LOOPBACK else address)


def member_ids(cfg: dict) -> list[str]:
    return list(cfg.get("services", {}).get("nanobot", {}).get("members", []))


def member_env_suffix(member: str) -> str:
    """`user1` -> `USER_1`.

    The underscore is deliberate: NANOBOT_API_SECRET_USER1 read as one mashed
    word, while USER_1 reads as what it is -- a key scoped to an id. The member
    id itself stays `user1` (it is woven through paths, topics and fixtures);
    only the environment-variable suffix carries the separator.
    """
    m = re.fullmatch(r"([A-Za-z]+)(\d+)", member)
    return f"{m.group(1)}_{m.group(2)}".upper() if m else member.upper()


def expand_per_member(keys: list[str], members: list[str]) -> list[str]:
    """`NANOBOT_API_SECRET_{M}` over [user1, user2] -> the two real key names."""
    expanded = []
    for key in keys:
        for member in members:
            expanded.append(key.replace("{M}", member_env_suffix(member)))
    return expanded


# --------------------------------------------------------------------------
# Secret checks
# --------------------------------------------------------------------------

def _audiocpp_list(cfg: dict, key: str, fallback: str) -> str:
    """One of audio.cpp's package lists, never empty.

    `none` is the one deliberate empty: a household that transcribes with
    faster-whisper has no use for an ASR package in audio.cpp, and until
    2026-09-21 the only way to say so was to leave a 1.15 GB model loaded on
    the card. The word travels as-is -- compose's `${VAR:-default}` would
    re-fill a blank -- and the entrypoint turns it into no entries.
    """
    svc = (cfg.get("services") or {}).get("audio-cpp") or {}
    listed = [p.strip() for p in str(svc.get(key) or "").split(",") if p.strip()]
    return ",".join(listed) if listed else fallback


def _audiocpp_model(cfg: dict) -> str:
    """The audio.cpp package the gateway asks for, with a working default."""
    svc = (cfg.get("services") or {}).get("audio-cpp") or {}
    chosen = str(svc.get("tts_model") or "").strip()
    served = [p.strip() for p in str(svc.get("tts_packages") or "").split(",")
              if p.strip()]
    # A chosen package that is no longer served would export a name the
    # container never installed, and the first request would 404. The served
    # list wins over a stale choice.
    if chosen and chosen in served:
        return chosen
    return served[0] if served else "supertonic_3_q8_0"


def _audiocpp_url(cfg: dict) -> str:
    """The audio.cpp base URL as the *host* sees it, or "" when it is off.

    Its compose publishes on `127.0.0.1:<port>` only, and its one consumer --
    the voice gateway -- shares the host's network namespace, so loopback is
    exactly what it needs and a container name is exactly what it cannot use.
    """
    svc = (cfg.get("services") or {}).get("audio-cpp") or {}
    if not svc.get("enabled", True):
        return ""
    role = str(svc.get("host") or "compute")
    address = str((((cfg.get("hosts") or {}).get(role)) or {})
                  .get("address") or "127.0.0.1")
    return f"http://{address}:{svc.get('port', 21014)}"


def derive_proxy_token(shared_secret: str, login: str) -> str:
    """The portal's per-person task-API token.

    Keyed on the **login id**, because that is what the portal hashes:
    `_proxy_user_token()` there is `sha256(f"{secret}:{username}")` over the
    name in users.json, and `_proxy_auth` looks the same name up with
    `find_user()` before it compares anything.

    This derived it from the *member* id, so the two never matched and the
    lookup never even got that far -- measured against the live portal on
    2026-08-30: member id and its token, 401; login id and a token derived from
    the login, 200 with the household's real data; login id with a token derived
    from the member, 401 again. So both halves have to be the login, and this is
    the half that is a credential.

    Kept here as well as in install.sh because the two must agree: the portal
    computes the same value at request time, and a mismatch shows up as task
    notification buttons that 401 silently rather than as anything visible.
    """
    return hashlib.sha256(f"{shared_secret}:{login}".encode()).hexdigest()


def derive_code_broker_token(secret: str, instance: str) -> str:
    """The token one assistant instance presents to the code broker.

    Same shape as the proxy token above and for the same reason: derived rather
    than stored, so rotating the secret cannot leave a stale copy behind in the
    credentials file. Per instance, because the whole point is that an agent can
    act for its own member and for nobody else -- the broker holds the projects'
    credentials and none of the family's, and the agents the reverse.
    """
    return hashlib.sha256(f"{secret}:{instance}".encode()).hexdigest()


def derive_alfred_mcp_token(secret: str, member: str) -> str:
    """The token opencode presents to one member's MCP bridge.

    Third of the same shape -- derived from a shared secret and the member,
    never stored -- so rotating the secret cannot leave a stale copy behind.

    It is deliberately *not* the code broker's token or the proxy's. Those open
    that person's code and that person's portal account respectively; this one
    only opens the bridge. Reusing one would mean the value sitting in
    opencode.json on the host, where a person can read it, is also the value
    that talks to the broker directly.
    """
    return hashlib.sha256(f"{secret}:{member}".encode()).hexdigest()


def derive_crawl4ai_secret(shared_secret: str, purpose: str) -> str:
    """crawl4ai's token and signing key, derived rather than stored.

    Fourth of the same shape as the three above, and the one whose reason is
    different. The others are credentials that gate access to something. This
    one is barely a credential at all: crawl4ai's entrypoint reads
    `CRAWL4AI_API_TOKEN` to decide its **socket bind**, and refuses to listen
    on anything but the container's own loopback without it. So an empty value
    does not mean "no auth", it means "unreachable" -- and there is nobody for
    the household to obtain a token *from*, because the server is theirs.

    Deriving it makes that plain. There is no key to generate, none to type,
    none to lose, and none sitting in the env file to go stale when
    PROXY_SHARED_SECRET is rotated. An existing household upgrading into
    crawl4ai gets a working one on the next deploy without being told to run
    anything -- which the previous arrangement, an installer-generated key
    declared `required:`, did not: it failed the contract check on every box
    that had not re-run the installer.

    `purpose` separates the two values so the bearer token and the JWT signing
    key are not the same string. They are used by different code paths inside
    that container and one is sent over the wire on every request.
    """
    return hashlib.sha256(
        f"{shared_secret}:crawl4ai:{purpose}".encode()).hexdigest()


def studio_url(cfg: dict) -> str:
    """http://<dns.studio>:<port> when home-studio is on, else ""."""
    svc = (cfg.get("services") or {}).get("home-studio") or {}
    name = str((cfg.get("dns") or {}).get("studio") or "").strip()
    if not svc.get("enabled") or not name:
        return ""
    # 21035 is home-studio's own default (NEW_SERVICES); 21040 is the registry's.
    return f"http://{name}:{svc.get('port', 21035)}"


def derive_studio_secret(shared_secret: str) -> str:
    """home-studio's secret, which the portal also holds to call it.

    The crawl4ai shape again: two containers must hold the same string, the
    household has nobody to obtain it from, and deriving it means neither
    end is ever out of step after PROXY_SHARED_SECRET is rotated.
    """
    return hashlib.sha256(f"{shared_secret}:home-studio".encode()).hexdigest()


def derive_studio_gpu_token(shared_secret: str) -> str:
    """What a program of the household's own presents to reserve the Studio's
    card. Separate from the Studio's secret because that one opens every
    person's projects; this reaches `/api/gpu` and nothing else."""
    return hashlib.sha256(f"{shared_secret}:home-studio:gpu".encode()).hexdigest()


def derive_omp_password(shared_secret: str) -> str:
    """The password every omp-serve here is started with, and the portal
    presents: derive_opencode_password's shape, its own label."""
    return hashlib.sha256(f"{shared_secret}:omp-server".encode()).hexdigest()


def derive_opencode_password(shared_secret: str) -> str:
    """The password every `opencode serve` here is started with, and that the
    portal and Caddy present to it.

    OpenCode 2 refuses every request without HTTP basic auth, and a server
    given no password makes up its own at each start and prints it in the log.
    So it is derived, the crawl4ai shape: three ends must hold the same string,
    there is nobody to obtain it from, and nothing has to be typed or stored.
    OpenCode 1 honours the same variable.
    """
    return hashlib.sha256(f"{shared_secret}:opencode-server".encode()).hexdigest()


def opencode_basic_auth(password: str) -> str:
    """The `Authorization: Basic` value for *password* as user `opencode`,
    which is what Caddy sends on for opencode's own interface."""
    return base64.b64encode(f"opencode:{password}".encode()).decode()


def derive_service_token(shared_secret: str, service: str) -> str:
    """A token that says "I am this container", not "I am this person".

    Fifth of the same shape, and the first whose subject is not a credential
    for something outside the house. The voice gateway and the camera wall
    report what the household's own models did, to HomeCore's `/stats/api/local`
    -- work that has no user, no session and no cookie behind it.

    Every other authenticated caller in this stack answers "which member is
    this", because every route that had one was reached on somebody's behalf.
    These are not, and the tempting shortcut -- lending them a member's derived
    proxy token -- would put a person's name on a row that belongs to a room,
    and hand a container that transcribes audio a credential that opens that
    person's mailbox config.

    So the namespace is separate. `svc:` can never collide with a login id,
    `find_user()` refuses it, and a leaked one buys nothing but the ability to
    write a row into a usage table. It must match `_service_token()` in
    HomeCore exactly; `test_deploy.py` pins the pair.
    """
    return hashlib.sha256(
        f"{shared_secret}:svc:{service}".encode()).hexdigest()


def collect_env(spec: dict, unit: dict, secrets: dict, cfg: dict,
                contributions: dict | None = None) -> dict[str, str]:
    """Build the complete environment one unit's compose file will interpolate.

    Three sources, in this order:

      1. The secrets the service declares -- and only those. That is what keeps
         the shared room-facing assistant from holding per-member credentials
         even when they exist in the env file.
      2. `env:` on the unit, interpolated against config/home-stack.yml. A value
         of `$OTHER_KEY` aliases a secret under the name the compose file
         actually reads.
      3. `state:` entries that name a variable, so a bind mount points at the
         absolute path the manifest declared.

    This function used to stop after (1) plus five HOME_STACK_* names, which
    meant the manifest's `state:` and port declarations were decorative: compose
    fell back to its own defaults, several of which are relative paths *inside*
    the directory the deployer rsyncs with --delete. `--check-contract` exists
    to keep that from happening again.
    """
    declared = spec.get("secrets", {}) or {}
    members = member_ids(cfg)

    required = list(declared.get("required", []))
    optional = list(declared.get("optional", []))
    per_member = expand_per_member(declared.get("per_member", []), members)
    # Each person's own credentials a plugin declared (`member_secrets:`),
    # exported under the same `_USER_<n>` names the members compose reads.
    per_member += expand_per_member(
        [f"{k}_{{M}}" for k in ((contributions or {}).get("member_secrets") or [])],
        members)

    env: dict[str, str] = {}
    missing: list[str] = []

    # Derived before the loops below, so a unit that declares these as
    # `required:` is satisfied without anything having been written to the
    # credentials file. Both the crawler and the assistants read the token, and
    # deriving it is what keeps the two ends holding the same string without a
    # copy of it existing anywhere on disk.
    if secrets.get("PROXY_SHARED_SECRET"):
        shared = secrets["PROXY_SHARED_SECRET"]
        secrets = {
            "CRAWL4AI_API_TOKEN": derive_crawl4ai_secret(shared, "token"),
            "CRAWL4AI_SECRET_KEY": derive_crawl4ai_secret(shared, "jwt"),
            "STUDIO_SECRET": derive_studio_secret(shared),
            "STUDIO_GPU_TOKEN": derive_studio_gpu_token(shared),
            "OPENCODE_PASSWORD": derive_opencode_password(shared),
            "OPENCODE_BASIC_AUTH": opencode_basic_auth(
                derive_opencode_password(shared)),
            "OMP_PASSWORD": derive_omp_password(shared),
            # The file still wins if somebody set one by hand: this is a
            # convenience, not a policy, and an operator who wants a specific
            # token should be able to have one.
            **secrets,
        }

    for key in required:
        if key in secrets:
            env[key] = secrets[key]
        else:
            missing.append(key)

    for key in optional + per_member:
        if key in secrets:
            env[key] = secrets[key]

    # Where each member sits in the *live* list, 1-based, so the assistant can
    # space its heartbeat without knowing who else is running.
    #
    # It derives that from the digits in NANOBOT_INSTANCE otherwise, and those
    # are not a dense sequence: member ids are monotonic and never reused (see
    # CLAUDE.md -- refilling a freed slot handed a new person the departed
    # member's derived token and backups), so a household that has seen
    # departures runs `user2` beside `user15`. `frac(n * phi)` is
    # low-discrepancy over a consecutive run and says nothing about a sparse
    # one: an id gap of 13 puts two instances 62s apart, a gap of 34 puts them
    # 23.7s apart -- worse than the hashing that walk replaced, and silent,
    # because the offsets still look spread when printed.
    #
    # The rank is the deployer's to know and only the deployer's: this is the
    # process holding the member list. The house instance is not in it and
    # takes index 0, which is where an unnumbered name already lands.
    #
    # Gated on the unit asking for it. Unconditionally, this put every member's
    # id and position into the environment of every unit of every service --
    # mqtt, paperless, the cameras on another box, and `nanobot-house`, the one
    # container CLAUDE.md says must hold no per-member material and whose
    # deploy asserts exactly that afterwards. A fourth, unconditional source
    # also breaks the promise the docstring above opens with, and would have
    # made the plugin guard below reject any plugin naming one of these keys.
    # Which model draws, for a unit that says it wants to know. Declared on the
    # unit rather than exported to everything: the room-facing assistant and
    # the per-member ones both draw; nothing else does, and an export nothing
    # reads is the shape this deployer keeps being bitten by.
    if unit.get("image_models"):
        env.update(image_model_env(cfg))

    if unit.get("member_stagger_index"):
        for rank, member in enumerate(members, start=1):
            env[f"NANOBOT_STAGGER_INDEX_{member_env_suffix(member)}"] = str(rank)

    # The code broker's per-member tokens, and the instance -> portal login map
    # it checks an access list against. Gated the same way and for the same
    # reason: this is per-member material, and the unit that does not run a
    # broker has no business holding it.
    #
    # The login, from the portal's own user store -- not the member id. This
    # read `f"{m}:{m}"` on the stated assumption that "the portal username *is*
    # the member id", which is the confusion the three-ids rule exists to
    # prevent: people sign in with a number, and `find_user()` at the other end
    # takes that number. The broker asked the registry about `user1`, the portal
    # answered `usuario desconocido`, and every git verb the assistant offers
    # returned 404 -- from two services that were both running and both healthy.
    #
    # A member with no portal account is left out rather than mapped to itself.
    # There is no request they could make, and an instance missing from this map
    # is refused before any registry call -- which is the failure you want on a
    # service handing out other people's code. Same rule as member_logins().
    if unit.get("code_broker_tokens") and "CODE_BROKER_SECRET" in env:
        logins = portal_logins(cfg)
        for member in members:
            env[f"CODE_BROKER_TOKEN_{member_env_suffix(member)}"] = \
                derive_code_broker_token(env["CODE_BROKER_SECRET"], member)
        env["CODE_BROKER_USERS"] = ",".join(
            f"{m}:{logins[m]}" for m in members if logins.get(m))

    # The MCP bridge's identity: which person this container serves, in all
    # three of the ids that name them, plus the token opencode must present.
    #
    # All three, because each is right in exactly one place and none is
    # derivable from the others -- the broker and the checkout are keyed on the
    # member, every portal request on the login, and paths on the share on the
    # folder. This is the conversion CLAUDE.md says to do once, at the edge; the
    # service itself does none.
    #
    # A member with no portal account gets no token, the same rule as the
    # broker map above and for the same reason: there is no request they could
    # make, and an empty value is refused at the door rather than somewhere
    # deeper.
    if unit.get("alfred_mcp_identity"):
        # One bridge per member, so one set of these per member. Every value is
        # derived from the member id -- the three ids that name the person, and
        # the two tokens they present -- which is what keeps a per-member value
        # from being right for one member and wrong for the next.
        #
        # A member with no portal account gets nothing rather than a token for
        # a name the portal cannot find: the share and the delegate endpoint
        # are reached with a login, and an empty one is refused at the door
        # instead of somewhere deeper. Same rule as the code broker map.
        by_id = {str(m.get("id")): m for m in (cfg.get("members") or [])}
        logins = portal_logins(cfg)
        wanted = _generator(GENERATORS["alfred-mcp"]).members(cfg)
        for member in wanted:
            if member not in by_id:
                raise DeployError(
                    f"{member!r} has the Programmer switched on but is not a "
                    f"member of this household.\n"
                    f"    Known members: "
                    f"{', '.join(sorted(by_id)) or '(none)'}")
            login = logins.get(member, "")
            if not login:
                raise DeployError(
                    f"{member!r} has the Programmer switched on but has no "
                    f"portal account.\n"
                    f"    The share and the delegate endpoint are reached with "
                    f"a login; create one on the admin page first.")
            suffix = member_env_suffix(member)
            env[f"ALFRED_MCP_LOGIN_{suffix}"] = login
            if "ALFRED_MCP_SECRET" in env:
                env[f"ALFRED_MCP_TOKEN_{suffix}"] = derive_alfred_mcp_token(
                    env["ALFRED_MCP_SECRET"], member)
            if "CODE_BROKER_SECRET" in env:
                env[f"CODE_BROKER_TOKEN_{suffix}"] = derive_code_broker_token(
                    env["CODE_BROKER_SECRET"], member)
            if "PROXY_SHARED_SECRET" in env:
                env[f"HOMECORE_PROXY_TOKEN_{suffix}"] = derive_proxy_token(
                    env["PROXY_SHARED_SECRET"], login)

    # Derived tokens: computed rather than read, so rotating the shared secret
    # cannot leave a stale derivation behind in the env file.
    if "PROXY_SHARED_SECRET" in env:
        # The variable is *named* after the member -- it says which container
        # receives it -- and its value is derived from that person's login,
        # which is what the portal hashes. Two ids, one line, and they are not
        # interchangeable: see derive_proxy_token.
        #
        # A member with no portal account gets no token rather than a token for
        # a name the portal cannot find. There is no request they could make,
        # and an empty value is refused at the door instead of somewhere deeper.
        proxy_logins = portal_logins(cfg)
        for member in members:
            name = f"HOMECORE_PROXY_TOKEN_{member_env_suffix(member)}"
            if name in per_member:
                login = proxy_logins.get(member)
                env[name] = (derive_proxy_token(env["PROXY_SHARED_SECRET"], login)
                             if login else "")

    if missing:
        raise DeployError(
            "missing required secrets: " + ", ".join(missing)
            + "\n    Fill them in secrets/smart-home-bot.env, or run: "
              "./home-stack install --generate-secrets"
        )

    # What plugins add to this service, if it is one they contribute to. Last,
    # so a contribution cannot quietly displace a secret or a manifest `env:`
    # value -- a plugin extends a core service, it does not reconfigure it.
    for key, value in ((contributions or {}).get("env") or {}).items():
        if key in env:
            raise DeployError(
                f"a plugin contributes {key}, which this service already sets"
            )
        env[key] = value
    rows = (contributions or {}).get("skills") or []
    if rows:
        env["NANOBOT_SKILL_SERVICES"] = skill_services_value(rows)

    # Settings every container gets.
    env["TZ"] = cfg["site"]["timezone"]
    env["HOME_STACK_DOMAIN"] = cfg["site"]["domain"]
    env["HOME_STACK_SITE_NAME"] = cfg["site"]["name"]
    env["HOME_STACK_HOST"] = cfg["site"]["host"]
    # The portal's public address, for the pages that send a person there. The
    # PHP entry page built this itself and hardcoded `:8443` while doing it, so
    # moving `services.home-core.port` sent every visitor to a closed port --
    # from a page whose whole job is the way in.
    env["HOME_STACK_PORTAL_URL"] = (
        f"https://{cfg['dns']['portal']}:{cfg['services']['home-core']['port']}"
        if (cfg.get("dns") or {}).get("portal")
        else f"https://hub.{cfg['site']['domain']}:{cfg['services']['home-core']['port']}"
    )
    env["HOME_STACK_DEFAULT_LOCALE"] = (cfg.get("locale") or {}).get("default", "en")
    env["HOME_STACK_LOCALES"] = ",".join((cfg.get("locale") or {}).get("available", ["en"]))
    # Containers that write into a bind mount run as the deploying user rather
    # than root, or the next deploy cannot read what they wrote.
    env.setdefault("UID", str(os.getuid()))
    env.setdefault("GID", str(os.getgid()))

    # HOST_HUB / HOST_COMPUTE / HOST_STORAGE used to be exported here, under
    # the comment "so a compose file can pin extra_hosts without a literal".
    # Nothing read them, anywhere, ever: a documented capability that had never
    # worked, which is the same decorative-declaration class the `state:` names
    # are checked for. They could not have done that job either -- an
    # `extra_hosts` entry needs `host-gateway`, a value Docker resolves, not an
    # address this deployer knows.
    #
    # So the gateway alias stays a literal in the compose files that need it.
    # What keeps that honest is not indirection but
    # `loopback_reachability_problems`: a service handed the gateway name
    # without the alias fails the contract check, which is exactly the mistake
    # the two units that needed this fix had made. Parameterising the literal
    # would only hide it from that check.

    # The configured names, for the few places a person sees one. Nothing
    # internal resolves these -- see the `dns:` comment in the config.
    for alias, name in (cfg.get("dns") or {}).items():
        env[f"DNS_{alias.upper()}"] = str(name)

    # State paths that name a variable.
    for entry in interpolate(unit.get("state", []), cfg):
        if entry.get("env"):
            env[entry["env"]] = entry["path"]

    # The unit's own settings. `$NAME` aliases a secret already collected above,
    # which is how a compose file reading SECRET_KEY is fed HOMECORE_SECRET_KEY.
    for name, value in interpolate(unit.get("env", {}), cfg).items():
        value = str(value)
        if value.startswith("$"):
            alias = value[1:]
            if alias in env:
                env[name] = env[alias]
            # An absent alias is left unset rather than set to "": an empty
            # credential fails as an outage, a missing one fails as config.
        else:
            env[name] = value

    # Settings that must be absent rather than empty. A program that checks a
    # value against a list of choices refuses to start on "" -- Paperless does,
    # for PAPERLESS_AI_LLM_EMBEDDING_BACKEND -- and a compose file cannot unset
    # a variable, only default it. Named here, an empty value is dropped, and a
    # compose entry declared without one (`KEY:`) then leaves it unset.
    for name in unit.get("env_omit_empty") or []:
        if env.get(name) == "":
            del env[name]

    return env


# --------------------------------------------------------------------------
# Running things, locally or over ssh
# --------------------------------------------------------------------------

def in_container() -> bool:
    """Is this deployer running inside a container?

    Matters because `is_local` short-circuits ssh and rsync for a loopback
    address, and that is right on a host and wrong in a container. The admin
    page runs the deployer as a subprocess of itself, which is exactly this
    shape.

    `/.dockerenv` covers Docker; the env var is the honest override and is also
    how a non-Docker runtime says so.
    """
    if os.environ.get("HOME_STACK_ALLOW_CONTAINER_LOCAL") == "1":
        return False
    if os.environ.get("HOME_STACK_IN_CONTAINER") == "1":
        return True
    return Path("/.dockerenv").exists()


def _skip_ignore(skip: list[str]):
    """A `shutil.copytree` ignore that skips a name only if it *is* what it says.

    A backup that quietly leaves something out is the failure this whole file is
    written against, so "there is a directory called venv" is not enough to drop
    it. `venv/` and `.venv/` are skipped only when they contain `pyvenv.cfg` --
    which is what makes a directory a virtualenv (PEP 405), and which a
    household's own directory that happens to share the name will not have.

    `__pycache__` needs no such test: the name is reserved by the interpreter
    and its contents are bytecode for source that is being copied anyway.

    An entry in `skip` carrying a glob character is matched with fnmatch
    instead of compared. That is how a per-entry rule can name a *kind* of file
    -- `*.log` inside a plugin checkout -- without needing a second mechanism
    beside this one. A plain name still has to match exactly, so nothing that
    used to be copied stops being copied.
    """
    marked = {"venv", ".venv"}
    globs = [p for p in skip if any(c in p for c in "*?[")]
    exact = {p for p in skip if p not in globs}

    def ignore(directory, names):
        out = set()
        for name in names:
            if name in exact:
                if name in marked and not (
                        Path(directory) / name / "pyvenv.cfg").is_file():
                    continue      # same name, different thing -- copy it
                out.add(name)
            elif any(fnmatch.fnmatch(name, g) for g in globs):
                # Only ever a file: a glob that matched a directory would drop
                # a whole subtree on a name coincidence, which is the failure
                # the `pyvenv.cfg` confirmation above exists to prevent.
                if (Path(directory) / name).is_file():
                    out.add(name)
        return out

    return ignore


class Target:
    """A machine to deploy to. `local` when the address is this box."""

    def __init__(self, role: str, host_cfg: dict, dry_run: bool):
        self.role = role
        address = str(host_cfg.get("address") or "").strip()
        if not address:
            # KeyError here is not a DeployError, so main()'s handler never saw
            # it and an unfilled address reached the operator as a traceback.
            raise DeployError(
                f"hosts.{role} has no address. Fill it in config/home-stack.yml, "
                f"or on the admin page.")
        self.address = address
        self.user = host_cfg.get("user") or os.environ.get("USER", "root")
        self.dry_run = dry_run
        self.is_local = self._detect_local()

    def _detect_local(self) -> bool:
        if self.address in _LOOPBACK:
            if in_container():
                # "Local" means this machine, and inside a container it does
                # not. Three separate things go wrong quietly: a verify `curl`
                # to 127.0.0.1 reaches the container rather than the host --
                # measured, the portal answers 200 on the host and nothing at
                # all in here -- state directories are created inside the
                # container while Docker auto-creates root-owned ones on the
                # host, and a `pre:` script writes where nobody will look.
                #
                # Containers do start, because the Docker socket is mounted, so
                # the failure is not "nothing happened". It is worse: the work
                # lands on one machine and the checking on another.
                raise DeployError(
                    f"hosts.{self.role} is {self.address}, but this deployer is "
                    f"running inside a container -- so that address is the "
                    f"container, not the machine the services run on.\n"
                    f"    Deploy from a shell on the host, or give "
                    f"hosts.{self.role} the machine's real address so this "
                    f"connects over ssh with the keys it already mounts.\n"
                    f"    Set HOME_STACK_ALLOW_CONTAINER_LOCAL=1 only if this "
                    f"container really does share the host's network and paths."
                )
            return True
        try:
            own = subprocess.run(
                ["hostname", "-I"], capture_output=True, text=True, timeout=5
            ).stdout.split()
            return self.address in own
        except Exception:
            return False

    def __str__(self) -> str:
        return f"{self.role} ({'local' if self.is_local else self.address})"

    def run(self, command: str, cwd: str | None = None,
            env: dict | None = None, check: bool = True,
            capture: bool = False, timeout: int | None = None):
        """Run a shell command on the target."""
        if self.is_local:
            full = command
            if cwd:
                full = f"cd {shlex.quote(cwd)} && {command}"
            argv = ["bash", "-c", full]
            run_env = {**os.environ, **(env or {})}
            stdin_payload = None
        else:
            # Env goes through `env -` on the remote side rather than through
            # the ssh command line, so secrets never appear in the remote
            # process list or in this machine's shell history.
            # Environment goes over stdin, never in the argv. As an `export`
            # prefix it appeared in `ps auxww` on this machine for the length of
            # the command, and sshd exec'd the same string on the target, so it
            # was equally visible there -- which is exactly what this comment
            # used to claim was avoided.
            remote = command
            if cwd:
                remote = f"cd {shlex.quote(cwd)} && {remote}"
            script = "".join(
                f"export {k}={shlex.quote(v)}\n" for k, v in (env or {}).items()
            ) + remote
            argv = [
                "ssh", *deploy_identity(),
                "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new",
                f"{self.user}@{self.address}", "bash -s",
            ]
            run_env = dict(os.environ)
            stdin_payload = script

        if self.dry_run:
            shown = command if len(command) < 300 else command[:300] + " ..."
            out.sub(f"[dry-run] {self}: {shown}")
            return subprocess.CompletedProcess(argv, 0, "", "")

        try:
            return subprocess.run(
                argv, check=check, text=True, timeout=timeout,
                env=run_env,
                input=stdin_payload,
                stdout=subprocess.PIPE if capture else None,
                stderr=subprocess.PIPE if capture else None,
            )
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or "").strip()
            if not detail and not self.is_local:
                # Without `capture`, stderr went to the terminal and is gone by
                # the time this is raised -- so a *connection* failure reads as
                # "the command failed", naming a mkdir that never ran. Ask ssh
                # once, quietly, purely to say why.
                #
                # This is what a changed host key looks like from here: the
                # deploy reported `mkdir -p ... failed` on a host it could not
                # open a session to at all.
                probe = subprocess.run(
                    ["ssh", *deploy_identity(),
                     "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                     f"{self.user}@{self.address}", "true"],
                    capture_output=True, text=True)
                if probe.returncode != 0:
                    why = (probe.stderr or "").strip().splitlines()
                    keep = [l for l in why if l.strip()
                            and not l.startswith("@")][:4]
                    raise DeployError(
                        f"cannot reach {self}, so nothing ran there:\n    "
                        + "\n    ".join(keep or ["ssh gave no reason"])
                    ) from exc
            raise DeployError(
                f"command failed on {self}: {command}"
                + (f"\n    {detail}" if detail else "")
                + self._disk_hint(detail)
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise DeployError(f"command timed out on {self}: {command}") from exc

    def push_file(self, local_file: Path, remote_path: str) -> None:
        """Copy a single file, for seeding config the service ships an example of."""
        if self.dry_run:
            out.sub(f"[dry-run] copy {local_file.name} -> {self}:{remote_path}")
            return
        # A directory here is not a destination, it is a symptom: the daemon
        # creates one when a compose file bind-mounts a *file* that does not
        # exist yet. Both `cp` and `scp` would then copy *into* it, and the
        # source here is usually a temporary -- so the service gets a directory
        # where it expects its file, holding something called tmpct9ytros.json,
        # and every deploy adds another one. Observed on the first deploy of
        # the dashboard, which is how this comment is this specific.
        if self.run(f"test -d {shlex.quote(remote_path)}", check=False).returncode == 0:
            raise DeployError(
                f"{remote_path} is a directory, not a file. Docker creates one "
                f"when it bind-mounts a file that is not there yet; remove it "
                f"and deploy again.")
        if self.is_local:
            shutil.copy2(local_file, remote_path)
            return
        self._rsync(
            ["scp", "-q", *deploy_identity(), "-o", "BatchMode=yes",
             "-o", "StrictHostKeyChecking=accept-new",
             str(local_file), f"{self.user}@{self.address}:{remote_path}"],
            f"copying {local_file.name}")

    def _rsync(self, args: list[str], what: str) -> None:
        """Run an rsync/scp, and fail the way the rest of the deployer does.

        `subprocess.run(check=True)` here let CalledProcessError escape as a
        raw traceback -- so a disk that filled during a push printed a Python
        stack and a truncated argv, and never reached the message that says
        what actually went wrong.
        """
        result = subprocess.run(args, capture_output=True, text=True)
        if result.returncode == 0:
            return
        detail = (result.stderr or "").strip()
        raise DeployError(
            f"{what} failed on {self}"
            + (f"\n    {detail.splitlines()[0]}" if detail else "")
            + self._owner_hint(detail)
            + self._disk_hint(detail))

    def _owner_hint(self, detail: str) -> str:
        """Say "somebody else owns this tree" when that is what happened.

        rsync reports it as `chgrp ... failed: Operation not permitted`, which
        reads like a permissions bug in the deployer rather than what it is: a
        directory written by a different account than the one deploying now.

        The way it happens here is a deploy from the admin page while that
        container still ran as root, followed by a deploy from a shell. Both
        are legitimate; the trees they leave are not interchangeable. The
        container runs as the deploying user now, so this is a hint about
        clearing up after the versions that did not.
        """
        if "Operation not permitted" not in detail and "Permission denied" not in detail:
            return ""
        # The deploy root only, and deliberately not the state tree. This hint
        # used to name both, and that advice broke a database: `paths.state`
        # holds directories a *service* owns under its own uid -- postgres runs
        # as 999, mosquitto as 1883 -- and chowning them to the deploying user
        # leaves a cluster that cannot read `global/pg_filenode.map` and
        # refuses every connection. The deploy root is the pushed tree and is
        # the deploying user's by definition; state is not.
        return ("\n    a tree here is owned by another account -- most likely "
                "root, from a deploy\n    that ran before the admin container "
                "dropped to your user. Give the pushed\n    tree back:\n"
                "      sudo chown -R \"$(id -un):$(id -gn)\" "
                f"{shlex.quote(str(Path(os.environ.get('HOME_STACK_DEPLOY_ROOT') or Path.home() / '.local/share/home-stack')))}\n"
                "    Not paths.state: the directories under it belong to the "
                "services that\n    run there, under their own uids, and "
                "taking those is how a database\n    stops being able to read "
                "its own files.")

    def _disk_hint(self, detail: str) -> str:
        """Say "the disk is full" when that is what happened.

        A build that fills the disk surfaces as whatever command happened to
        be running when the last byte went -- an rsync exiting 11, a docker
        build failing to write a layer -- and the reader is left with
        `rsync error: error in file IO (code 11)` and no idea it was space.
        Images here total around 30 GB and a rebuild needs headroom, so this is
        not an unusual way to fail.
        """
        # The explicit string only. rsync's code 11 is "error in file IO",
        # which is a full disk often enough to guess at and not often enough to
        # assert -- and a wrong diagnosis sends somebody to clean a disk that
        # was never the problem.
        if "No space left on device" not in detail:
            return ""
        # Reported, not asserted: by the time this runs, the failed build's
        # layers may already have been cleaned up, so the disk can look roomy
        # again. "It ran out" is what is known; "it is full now" is not.
        try:
            probe = self.run("df -h / | tail -1", check=False, capture=True)
            free = (probe.stdout or "").split()
            where = f" ({free[3]} of {free[1]} free now)" if len(free) > 3 else ""
        except Exception:                                   # noqa: BLE001
            where = ""
        return (f"\n    {self} ran out of disk{where}. Nothing was left "
                f"half-written -- the deploy stops before replacing a running "
                f"service -- but it did not finish.\n"
                f"    Reclaim what is not in use and run it again:\n"
                f"      docker image prune -af && docker builder prune -af")

    def pull(self, remote_path: str, local_path: Path,
             is_dir: bool = True, skip: "list[str] | None" = None) -> bool:
        """Fetch state *from* this target. The other direction from push().

        Backups need this and nothing else did, so it did not exist: the
        backup tool copied every path with shutil, which is correct only while
        every role points at this machine. Give `home-paperless` a real address
        -- which the config explicitly supports -- and the documents, the
        database and the camera recordings all read as absent, the backup
        verifies green because absent paths are skipped, and retention then
        deletes the last archive that had them.

        Returns False when the path is not there, which is an ordinary answer:
        a service can be enabled and not yet deployed.

        `skip` names directories not worth copying -- see `REGENERABLE` in
        backup.py. Local copies confirm what they skip by looking inside it;
        the remote path cannot, and matches on the name alone. That asymmetry
        is deliberate and is stated where it matters, in `REGENERABLE`.
        """
        if not self.is_local:
            probe = self.run(f"test -e {shlex.quote(remote_path)}",
                             check=False, capture=True)
            if probe.returncode != 0:
                return False
        elif not Path(remote_path).exists():
            return False

        local_path.parent.mkdir(parents=True, exist_ok=True)
        if self.is_local:
            src = Path(remote_path)
            if src.is_dir():
                ignore = _skip_ignore(skip) if skip else None
                shutil.copytree(src, local_path, dirs_exist_ok=True,
                                symlinks=True, ignore=ignore)
            else:
                shutil.copy2(src, local_path)
            return True

        # -a preserves ownership and times, which a restore needs; no --delete,
        # because the destination is a fresh directory inside the archive.
        args = ["rsync", "-a", "-e",
                "ssh " + " ".join(shlex.quote(a) for a in deploy_identity())
                + " -o BatchMode=yes -o StrictHostKeyChecking=accept-new"]
        for name in (skip or []):
            args += ["--exclude", name]
        source = f"{self.user}@{self.address}:{remote_path}"
        if is_dir:
            source += "/"
            local_path.mkdir(parents=True, exist_ok=True)
        args += [source, str(local_path)]
        self._rsync(args, f"fetching {remote_path}")
        return True

    def push(self, local_dir: Path, remote_dir: str) -> None:
        """Ship a service directory. Excludes are what a container must never
        receive: local secrets, git metadata, and build residue."""
        if self.is_local and str(local_dir) == remote_dir:
            return
        excludes = list(TREE_EXCLUDES)
        args = ["rsync", "-a", "--delete"]
        for pattern in excludes:
            args += ["--exclude", pattern]
        args.append(f"{local_dir}/")
        if self.is_local:
            args.append(f"{remote_dir}/")
        else:
            args += ["-e", "ssh " + " ".join(shlex.quote(a) for a in deploy_identity())
                     + " -o BatchMode=yes -o StrictHostKeyChecking=accept-new"]
            args.append(f"{self.user}@{self.address}:{remote_dir}/")

        if self.dry_run:
            # A staged build context lives under /tmp, so it has no path
            # relative to the repository to report.
            try:
                shown = local_dir.relative_to(ROOT)
            except ValueError:
                # A staged context lives under /tmp and a plugin unit lives
                # outside this repository; neither has a path relative to it.
                shown = (local_dir if local_dir.is_dir()
                         else "<staged build context>")
            out.sub(f"[dry-run] rsync {shown} -> {self}:{remote_dir}")
            return
        self.run(f"mkdir -p {shlex.quote(remote_dir)}")
        self._rsync(args, f"shipping {Path(local_dir).name}")


# --------------------------------------------------------------------------
# Verification
# --------------------------------------------------------------------------

def poll(target: Target, test_cmd: str, timeout: int, what: str,
         on_fail: str | None = None, cwd: str | None = None) -> None:
    """Poll until a command succeeds or the deadline passes.

    Written as a deadline rather than a sleep because the two failures it has
    to tell apart -- a service that is slow and a service that is broken --
    look identical for the first few seconds and completely different at 120.
    """
    if target.dry_run:
        out.sub(f"[dry-run] verify: {what}")
        return

    deadline = time.time() + timeout
    while True:
        result = target.run(test_cmd, cwd=cwd, check=False, capture=True)
        if result.returncode == 0:
            out.ok(what)
            return
        if time.time() >= deadline:
            out.fail(f"{what} - no answer within {timeout}s")
            if on_fail:
                out.fail(on_fail)
            raise DeployError(f"verification failed: {what}")
        time.sleep(3)


def verify(target: Target, checks: list, cfg: dict, env: dict,
           service_dir: str) -> None:
    for raw in checks:
        check = interpolate(raw, cfg)

        if "http" in check:
            url = check["http"]
            flags = "-sS -m 10"
            if check.get("insecure"):
                flags += " -k"
            if check.get("follow"):
                flags += " -L"
            expect = check.get("expect_json")
            if expect:
                # Assert the payload, not the status. `curl -sf` does not fail
                # on a 3xx, and this check once went green against a different
                # service's redirect on the same port while the real one
                # crash-looped.
                key, want = next(iter(expect.items()))
                # Match the value quoted or bare. Wrapping it in quotes
                # unconditionally meant a JSON boolean never matched: ntfy
                # answers {"healthy":true}, the check looked for "true", and a
                # perfectly healthy container failed its whole timeout.
                literal = "true" if want is True else "false" if want is False else str(want)
                cmd = (
                    f"curl {flags} {shlex.quote(url)} "
                    f"| grep -qE '\"{key}\"[[:space:]]*:[[:space:]]*\"?{literal}\"?'"
                )
            elif check.get("expect"):
                # The same idea for an endpoint that does not answer in JSON:
                # Homepage's healthcheck is the four bytes `up`, and "did it
                # answer" is satisfied by its own 404 page.
                cmd = (f"curl {flags} {shlex.quote(url)} "
                       f"| grep -qF {shlex.quote(str(check['expect']))}")
            elif check.get("expect_status"):
                # For a page whose body is generated, translated, or otherwise
                # not safe to grep, where the failure is the status itself.
                # `-f` is not enough: it treats every 4xx and 5xx alike and
                # passes on a 3xx, and "it redirected somewhere" has already
                # been mistaken here for "it works".
                want = int(check["expect_status"])
                cmd = (f"test \"$(curl {flags} -o /dev/null -w '%{{http_code}}' "
                       f"{shlex.quote(url)})\" = {want}")
            else:
                cmd = f"curl {flags} -f -o /dev/null {shlex.quote(url)}"
            if check.get("fallback_http"):
                cmd += f" || curl {flags} -f -o /dev/null {shlex.quote(check['fallback_http'])}"
            poll(target, cmd, check.get("timeout", 60), f"{url} answers",
                 check.get("fail_message"))

        elif "https_resolve" in check:
            # --resolve rather than a Host header, and never -k: the question
            # is whether a client trusting the right CA accepts what we serve
            # for that name.
            name = check["https_resolve"]
            port = check.get("port", 443)
            ca = check.get("ca")
            # Fail on a missing CA rather than silently dropping --cacert and
            # validating a local-CA certificate against the system trust store,
            # which can only ever fail -- and would fail for the wrong reason.
            ca_flag = ""
            if ca:
                probe = target.run(f"test -s {shlex.quote(ca)}", cwd=service_dir,
                                   check=False, capture=True)
                if probe.returncode == 0:
                    ca_flag = f"--cacert {shlex.quote(ca)}"
                elif not target.dry_run:
                    out.sub(f"no {ca} on the target; validating against the "
                            f"system trust store")
            # The path, and something the body has to contain. Both matter,
            # and this check had neither.
            #
            # Caddy answers an *empty 200* for a name whose TLS it can serve
            # but whose site block does not exist -- and the local CA
            # certificate carries `*.<domain>`, so it can serve TLS for every
            # name in the house. This check was `curl -f -o /dev/null` against
            # `/`, which passes on exactly that. The Caddyfile's site addresses
            # were literals from another household while this reported the
            # proxy healthy on every deploy.
            path = check.get("path", "/")
            url = f"https://{name}{path}"
            expect = check.get("expect_json")
            if expect:
                key, want = next(iter(expect.items()))
                literal = ("true" if want is True else "false" if want is False
                           else str(want))
                body = (f"| grep -qE '\"{key}\"[[:space:]]*:"
                        f"[[:space:]]*\"?{literal}\"?'")
            elif check.get("expect"):
                body = f"| grep -qF {shlex.quote(str(check['expect']))}"
            else:
                # No payload named: still better than -o /dev/null, because an
                # empty body is what the failure above looks like.
                body = "| grep -q ."
            cmd = (
                f"curl -sS -f {ca_flag} "
                f"--resolve {name}:{port}:127.0.0.1 {shlex.quote(url)} {body}"
            )
            # `fail_message` reaches poll here too. Two checks in the manifest
            # carry one -- and they are the ones whose failure is least
            # self-explanatory ("no site block matched it") -- and it was being
            # dropped on the floor.
            poll(target, cmd, check.get("timeout", 60),
                 f"{name} served with a trusted certificate",
                 check.get("fail_message"), cwd=service_dir)

        elif "chat_completion" in check:
            spec = check["chat_completion"]
            token = env.get(spec["bearer"], "")
            body = json.dumps({
                "channel": "voice",
                "chat_id": "deploy-smoke",
                "messages": [{"role": "user", "content": spec["prompt"]}],
            })
            cmd = (
                f"curl -sS -f -m {spec.get('timeout', 90)} "
                f"-X POST {shlex.quote(spec['url'])} "
                f"-H {shlex.quote('Authorization: Bearer ' + token)} "
                f"-H 'Content-Type: application/json' "
                f"-d {shlex.quote(body)} "
                f"| grep -qi {shlex.quote(spec['expect_contains'])}"
            )
            poll(target, cmd, spec.get("timeout", 90),
                 "the assistant answered a real turn")

        elif "container_env_absent" in check:
            spec = check["container_env_absent"]
            # `! docker exec ... | grep -q` reports the *pipeline's* status,
            # which is grep's. When docker itself fails -- container not
            # running, renamed, docker not on PATH -- grep sees no input, exits
            # 1, and `!` turns that into success. The one check protecting the
            # credential boundary could not fail in the case that mattered.
            # Capture the environment first, prove we got it, then search it.
            probe = target.run(
                f"docker exec {shlex.quote(spec['container'])} env",
                check=False, capture=True)
            if not target.dry_run:
                if probe.returncode != 0:
                    raise DeployError(
                        f"could not read {spec['container']}'s environment, so "
                        f"the credential boundary is unverified: "
                        f"{(probe.stderr or '').strip()[:200]}"
                    )
                if not (probe.stdout or "").strip():
                    raise DeployError(
                        f"{spec['container']} reported an empty environment; "
                        f"refusing to treat that as proof of anything"
                    )
                offending = [
                    line for line in probe.stdout.splitlines()
                    if re.search(spec["pattern"], line)
                ]
                if offending:
                    names = ", ".join(sorted(l.split("=")[0] for l in offending))
                    raise DeployError(
                        spec.get("fail_message",
                                 f"{spec['container']} holds environment it "
                                 f"must not have") + f": {names}"
                    )
            out.ok(f"{spec['container']} holds no credential it must not have")

        elif "mqtt_roundtrip" in check:
            spec = check["mqtt_roundtrip"]
            # Run the client inside the broker's own container. Shelling out to
            # mosquitto_pub on the target assumed mosquitto-clients was
            # installed there, which nothing checks and nothing installs -- the
            # poll spent its whole timeout collecting exit 127 while the broker
            # was up and healthy.
            container = spec.get("container", "mqtt-broker")
            cmd = (
                f"docker exec {shlex.quote(container)} "
                f"mosquitto_pub -h 127.0.0.1 -p 1883 "
                f"-t {shlex.quote(spec['topic'])} -m deploy-probe -q 1"
            )
            poll(target, cmd, spec.get("timeout", 30),
                 "broker accepts a publish")

        elif "container_healthy" in check:
            # For a service with no published port: the broker answers on
            # 8910 inside a bridge network and nothing on the host can reach
            # it, so every check this loop had was blind to whether it was
            # running at all. It was not -- `command:` under an ENTRYPOINT that
            # ends in `exec nanobot "$@"` became `nanobot python -m ...`, and
            # the container crash-looped through 73 restarts while the deploy
            # reported success, because the only thing verified was an agent's
            # port on the host.
            #
            # Docker's own answer, because the compose file already declares
            # the healthcheck and a second copy of it here would drift. A
            # crash-looping container is `restarting`, which is neither
            # `running` nor `healthy`, so this catches it either way.
            name = check["container_healthy"]
            fmt = ("{{.State.Status}} "
                   "{{if .State.Health}}{{.State.Health.Status}}{{else}}"
                   "none{{end}}")
            cmd = (f"test \"$(docker inspect --format {shlex.quote(fmt)} "
                   f"{shlex.quote(name)} 2>/dev/null)\" = \"running healthy\" "
                   f"|| test \"$(docker inspect --format {shlex.quote(fmt)} "
                   f"{shlex.quote(name)} 2>/dev/null)\" = \"running none\"")
            poll(target, cmd, check.get("timeout", 90),
                 f"{name} is running", check.get("fail_message"))

        elif "script" in check:
            # Unit-relative, like `test.mount.from` beside it: push() sends the
            # *contents* of the unit directory, so a repo-relative path here
            # resolves to <remote_dir>/services/<svc>/... and never exists.
            script = check["script"]
            args = " ".join(shlex.quote(str(a)) for a in check.get("args", []))
            cmd = f"python3 {shlex.quote(script)} {args}"
            result = target.run(cmd, cwd=service_dir, env=env, check=False,
                                capture=True, timeout=check.get("timeout", 180))
            if result.returncode != 0 and not target.dry_run:
                raise DeployError(
                    f"{script} failed\n    {(result.stderr or '').strip()}"
                )
            out.ok(f"{Path(script).name} passed")

        else:
            raise DeployError(
                f"unrecognised verify check {sorted(check)!r}. A check this "
                f"loop does not understand used to fall through and report "
                f"nothing, which made a typo in the manifest look like a pass."
            )


# --------------------------------------------------------------------------
# Deploying one service
# --------------------------------------------------------------------------

def build_vps_caddyfile(cfg: dict) -> str:
    """The vhost block for the VPS's own Caddy, with the household's domain.

    Generated rather than shipped: the file in git named `chat.home`, an
    internal name, which is the one thing it cannot be on a public host -- so
    everybody had to hand-edit it, and the instructions above it said so.

    Deliberately *not* installed. This writes the file; appending it to
    /etc/caddy/Caddyfile and reloading is left to a person, because that file
    belongs to the machine rather than to this stack and may already terminate
    TLS for things this deploy knows nothing about.
    """
    vps = (cfg.get("cloud") or {}).get("vps") or {}
    domain = str(vps.get("domain") or "").strip()
    email = str(vps.get("acme_email") or "").strip()
    port = vps.get("proxy_port", 8080)

    if not domain:
        return (
            "# No `cloud.vps.domain` is set, so there is no name to serve and\n"
            "# no certificate to get. The proxy answers on 127.0.0.1:"
            f"{port} and\n"
            "# whatever fronts it decides what it is called.\n"
            "#\n"
            "# Set cloud.vps.domain in config/home-stack.yml and deploy again.\n"
        )

    lines = [
        "# Generated by deploy/deploy.py from cloud.vps.domain.",
        "#",
        "# Append to the VPS's /etc/caddy/Caddyfile and `systemctl reload caddy`.",
        "# Not installed automatically: that file belongs to the machine, and it",
        "# may already terminate TLS for vhosts this stack knows nothing about.",
        "#",
        "# flush_interval -1 disables response buffering. The assistant answers",
        "# over SSE, and with buffering on a reply arrives as one lump when the",
        "# stream closes instead of word by word.",
    ]
    if email:
        lines += ["", "# Certificate expiry notices go here.", "{", f"\temail {email}", "}"]
    lines += [
        "",
        f"{domain} {{",
        "\tencode gzip",
        f"\treverse_proxy 127.0.0.1:{port} {{",
        "\t\tflush_interval -1",
        "\t}",
        "}",
        "",
    ]
    return "\n".join(lines)


# The five groups the Alfred app's Apps menu is drawn in. A tile names one to
# appear there; naming none leaves it on the wall only, which is what every
# tile did before this existed.
#
# Validated against this set rather than passed through, because the failure of
# a typo is invisible: `menu: cassa` would write a group the template never
# renders, the entry would simply not appear, and the plugin author would be
# looking at a correct-looking file. A deploy that stops and names the four is
# the cheaper answer.
#
# Which badge an entry gets is decided by its URL, not by its group -- an
# absolute `http://...` is a house-network link and is marked as one, a path is
# served by this app. That is the existing rule in chat.html and a plugin
# inherits it, so a plugin that gets itself proxied later changes its href and
# nothing else.
APP_MENU_GROUPS = ("panels", "professions", "casa", "advanced", "settings")


def tile_menu(tile: dict, where: str) -> str:
    """The Apps-menu group a tile asked for, or "" for wall-only."""
    group = str(tile.get("menu") or "").strip().lower()
    if not group:
        return ""
    if group not in APP_MENU_GROUPS:
        raise DeployError(
            f"{where}: menu: {group!r} is not one of "
            f"{', '.join(APP_MENU_GROUPS)}")
    return group


def tile_icon(value) -> str:
    """An icon for a tile, or the one that means "somebody else's service".

    The dashboard draws whatever this returns as text, so an icon is an emoji
    -- not a name from an icon set. Plugins written against the gethomepage
    dashboard say `icon: mdi-light-switch`, which would render as the literal
    string; those are answered with the generic glyph rather than with their
    own name in six-point type. Anything entirely ASCII is such a name.
    """
    text = str(value or "").strip()
    return text if text and not text.isascii() else "\N{ELECTRIC PLUG}"


# The Programmer's shell rules, one source for both harnesses. omp's guard
# extension (deploy/host/omp/guard.ts) gets them as they are, in guard.json: it
# reads a command the way the shell does, so it can let `git -C dir log` pass
# and stop `git -C dir merge`. OpenCode only has globs over the command line,
# where last match wins, and `opencode_bash_rules` renders those from the same
# lists: coarser, and always on the refusing side.
PROGRAMMER_SHELL = {
    # Git that only reads, whatever comes before or after the verb. A verb not
    # here is refused, which is also what an alias gets. `branch`, `tag`,
    # `remote`, `stash`, `worktree`, `config` and `fetch` have writing forms;
    # the guard tells them apart by their arguments. `add`, `apply`, `init` and
    # `clone` touch only files in the checkout.
    "git_read": [
        "log", "diff", "show", "status", "rev-parse", "rev-list", "merge-base", "merge-tree",
        "ls-files", "ls-tree", "ls-remote", "cat-file", "blame", "annotate", "grep", "shortlog",
        "describe", "name-rev", "for-each-ref", "show-ref", "show-branch", "diff-tree",
        "diff-index", "diff-files", "range-diff", "cherry", "count-objects", "check-ignore",
        "check-attr", "check-ref-format", "var", "version", "help", "whatchanged", "reflog",
        "fsck", "archive", "bundle", "format-patch", "hash-object", "patch-id", "stripspace",
        "add", "apply", "init", "clone", "lfs", "branch", "tag", "remote", "stash", "worktree",
        "submodule", "notes", "symbolic-ref", "config", "fetch"],
    "git_deny": [
        # Writes a commit.
        "commit", "revert", "am",
        # Moves a ref, or the work under it.
        "merge", "rebase", "cherry-pick", "checkout", "switch", "branch", "reset", "tag",
        "update-ref", "symbolic-ref", "bisect", "filter-branch", "worktree", "submodule",
        # Loses uncommitted work, or hides it. `stash` is here for the second
        # reason: stash, merge, pop is how a dirty tree gets past the broker's
        # refusal to merge one.
        "restore", "clean", "stash", "rm", "mv",
        # Sends to a remote, or decides which one. `fetch` only reads one.
        "push", "pull", "remote"],
    # What the family is using runs in containers and user units, and a restart
    # there is the lights or the chat going away (2026-12-24: all of these were
    # allowed). Reading stays: `ps`, `logs`, `docker exec X cat /app/...`.
    "docker_read": ["ps", "logs", "images", "stats", "top", "version", "info", "port", "diff",
                    "history", "search", "events", "ls", "list"],
    "compose_read": ["ps", "logs", "ls", "images", "version", "top", "port"],
    "docker_deny": ["stop", "start", "restart", "kill", "rm", "rmi", "down", "up", "pause",
                    "unpause", "update", "rename", "prune", "recreate", "push", "pull", "tag",
                    "load", "import", "commit", "swarm"],
    "systemctl_read": ["status", "is-active", "is-enabled", "is-failed", "is-system-running",
                       "show", "cat", "help", "get-default", "list-units", "list-unit-files",
                       "list-timers", "list-sockets", "list-dependencies", "list-jobs", "list-paths"],
    "systemctl_deny": ["start", "stop", "restart", "try-restart", "reload",
                       "reload-or-restart", "kill", "enable", "disable", "reenable", "mask", "unmask",
                       "edit", "revert", "set-property", "reset-failed", "daemon-reload", "daemon-reexec",
                       "isolate", "link", "set-environment", "unset-environment", "import-environment",
                       "poweroff", "reboot", "halt", "suspend", "hibernate"],
    "home_stack_read": ["list", "check", "plan", "models", "help"],
    "home_stack_deny": ["deploy", "install", "backup", "gpu", "ollama", "llamacpp", "card", "improve"],
    # Another account, another namespace, or the machine itself.
    "never": ["sudo", "su", "doas", "pkexec", "runuser", "systemd-run", "nsenter", "chroot",
              "unshare", "machinectl", "loginctl", "busctl", "at", "batch", "reboot", "shutdown",
              "poweroff", "halt"],
    # The benchmark's answer key, by any route to it -- `cat`, `git show HEAD:…`,
    # a grep. A fixer that can read the cases can fix to the test
    # (docs/self-improvement.md); `improve start` leaves the file out of the
    # worktree, and this refuses the rest.
    "hidden": ["bench/cases.json"],
    # Installing into the account the shell runs as, past the distribution's
    # own refusal. Measured 2026-11-28: a local-model turn without pytest in
    # its checkout ran `pip install --break-system-packages pytest`, which put
    # it in the person's ~/.local. A project's own venv (`uv sync`,
    # `.venv/bin/pip`) needs no such flag.
    "flags": ["--break-system-packages"],
}


def opencode_bash_rules(shell: dict) -> dict:
    """PROGRAMMER_SHELL as OpenCode's `permission.bash`: globs, last match wins."""
    rules = {"*": "allow"}
    # `rm` and `mv` end at a space: `*git rm*` is also `git rmdir-something`.
    rules.update({f"*git {v}{' ' if v in ('rm', 'mv') else ''}*": "deny" for v in shell["git_deny"]})
    # A refspec moves a local branch.
    rules["*git fetch*:*"] = "deny"
    # The verb patterns match a literal `git <verb>`, so a word between the two
    # slips past every one of them. Measured: `git -C . merge master` ran, and
    # answered "Already up to date." These forms are how you point git at
    # another tree, and a glob cannot see which verb follows.
    for form in ("git -C", "git -c", "git --git-dir", "git --work-tree", "git --exec-path",
                 "GIT_DIR=", "GIT_WORK_TREE="):
        rules[f"*{form}*"] = "deny"
    for v in shell["docker_deny"]:
        rules[f"*docker {v}*"] = rules[f"*docker* compose* {v}*"] = "deny"
        rules[f"*docker-compose* {v}*"] = "deny"
    rules.update({f"*systemctl*{v}*": "deny" for v in shell["systemctl_deny"]})
    rules.update({f"*home-stack {v}*": "deny" for v in shell["home_stack_deny"]})
    rules["*deploy/deploy.py*"] = "deny"
    # `at` and `su` are inside too many words for a glob.
    rules.update({f"*{v} *": "deny" for v in shell["never"] if len(v) > 2})
    rules.update({f"*{x}*": "deny" for x in shell["hidden"] + shell["flags"]})
    # The read-only spellings come back after the refusals above. `git branch`
    # and `git tag` with no arguments *list*; refusing them refuses the plainest
    # answer to "what is on this checkout". Exact strings, not globs: an
    # argument that could mutate must not slip in behind one.
    rules.update({x: "allow" for x in (
        "git branch", "git branch -a", "git branch -v", "git branch -vv", "git branch --all",
        "git branch --list", "git branch --show-current", "git tag", "git tag -l", "git tag --list",
        "git remote -v")})
    return rules


PROGRAMMER_BASH_RULES = opencode_bash_rules(PROGRAMMER_SHELL)


# Where the Programmer's shell may name a path although it is outside the
# workspace: the system's own binaries and libraries, and the devices a command
# line redirects to. OpenCode lets these through as well; without them `make
# 2>/dev/null` and `/usr/bin/env python3` are refused, and a refusal nobody can
# act on is one the model works around. A process's state under /proc and the
# serial ports a board shows up on (/dev/ttyUSB*, /dev/ttyACM*) are the guard's
# own to tell apart.
OMP_GUARD_SYSTEM = ["/usr", "/bin", "/sbin", "/lib", "/lib64", "/opt", "/etc/alternatives",
                    "/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "/dev/zero",
                    "/dev/urandom", "/etc/os-release"]


def omp_cloud_env(cloud_model: str, anthropic_key: str, openai_key: str) -> str:
    """The cloud models omp-serve may be asked for, and their keys: the
    Programmer's own and every one the settings page can switch it to."""
    keys = {"anthropic": anthropic_key, "openai": openai_key}
    if not cloud_model or not keys.get(cloud_model.split("/", 1)[0]):
        return ""
    models = dict.fromkeys([cloud_model, *(f"{p}/{m}" for p, m in SWITCH_MODELS if keys[p])])
    passed = [p for p, key in keys.items() if key]
    return (f"OMP_EXTRA_MODELS={','.join(models)}\n"
            f"OMP_PASS_ENV={','.join(LIVE_PROVIDERS[p] for p in passed)}\n"
            + "".join(f"{LIVE_PROVIDERS[p]}={keys[p]}\n" for p in passed))


def omp_servers(cfg: dict) -> dict[str, str]:
    """`{member: url}` of every omp-serve, or {} unless the local model's
    harness is omp. Same members, same order as opencode_servers: each member's
    omp holds that member's MCP token, for the reason opencode does."""
    servers = opencode_servers(cfg)
    if not servers or opencode_fallback(cfg).get("harness") != "omp":
        return {}
    return {m: f"http://127.0.0.1:{OMP_SERVE_PORT_BASE + i}" for i, m in enumerate(servers)}


def build_omp_models(fallback: dict) -> str:
    """models.yml: the one provider omp is given, the local model, by the same
    socket opencode uses -- so the card reservation and the start on demand
    are the same for both.

    `thinkingFormat: qwen-chat-template` is what makes `--thinking off` off.
    Without it omp sends `enable_thinking: false` beside the template kwargs
    rather than in them, and llama.cpp's template reasons anyway -- measured
    2026-11-28: 1242 thinking characters on a turn run "off", none with it.
    """
    conf = {"providers": {fallback["provider"]: {
        "baseUrl": f"http://127.0.0.1:{fallback['port']}/v1",
        "api": "openai-completions",
        # The variable's name; omp reads the value from its environment.
        "apiKey": OPENCODE_FALLBACK_KEY_ENV,
        "compat": {"supportsDeveloperRole": False, "supportsReasoningEffort": True,
                   "thinkingFormat": "qwen-chat-template"},
        "models": [{"id": OMP_MODEL_ID, "name": "This house (local)",
                    "contextWindow": fallback["context"], "maxTokens": 16384,
                    "reasoning": True}],
    }}}
    provider = conf["providers"][fallback["provider"]]
    thinking = fallback.get("omp_thinking") or "off"
    if thinking != "off":
        # The level itself, in the template's kwargs (chat_template_kwargs.
        # reasoning_effort) -- the word omp's --thinking carries. Only when
        # on: the off path above is the measured one and stays as it was.
        provider["compat"]["qwenTemplateReasoningEffort"] = True
        provider["models"][0]["thinking"] = {
            "mode": "effort", "efforts": [x for x in OMP_THINKING_LEVELS if x != "off"],
            "defaultLevel": thinking}
    if fallback.get("omp_sampling"):
        provider["compat"]["extraBody"] = dict(fallback["omp_sampling"])
    return json.dumps(conf, indent=2) + "\n"     # JSON is YAML


def house_search_url(cfg: dict) -> str:
    """The house's own SearXNG as the host sees it, or '' while home-search is off."""
    if not (((cfg.get("services") or {}).get("home-search") or {}).get("enabled")):
        return ""
    return interpolate("http://{hosts.compute.address}:{services.home-search.port}", cfg)


# omp's tools. `task` (its sub-agents) is left out on purpose: nothing counts
# what the Programmer spends yet, so theirs would escape the spend limits
# (docs/opencode-programmer.md).
OMP_TOOLS = "read,bash,edit,write,grep,glob,todo,lsp"


def build_omp_settings(fallback: dict, search: str = "") -> str:
    """config.yml: compaction where the household runs it (160k of a 256k
    window), MCP tools as tools rather than behind a discovery tool, and
    nothing that reaches out on its own.

    *search* is the house's SearXNG. omp's own chain is eleven services, most
    of them other people's, so it is replaced by that one with no fallback; and
    `webKeyless` off keeps opening a page from going through a reader service.

    omp-serve also passes this file as `--config`, which wins over a project's
    own `.omp/config.yml`: omp starts in the project's folder, and what a
    repository carries (MCP servers, language servers, extensions) is a command
    omp would run without the guard seeing it."""
    conf = {
        "compaction": {"enabled": True, "thresholdTokens": fallback["omp_compact_at"]},
        "tools": {"xdev": False},
        "bash": {"autoBackground": {"enabled": False}},
        "startup": {"checkUpdate": False},
        "dev": {"autoqa": False},
        "marketplace": {"autoUpdate": "off"},
        "extensions": [],
        "mcp": {"enableProjectConfig": False},
        "lsp": {"projectConfig": False, "localBinaries": False, "shared": False},
        "providers": {"webKeyless": False},
        "web_search": {"enabled": bool(search)},
        # A photo for the local model, which cannot see, would otherwise be
        # described by whatever model can: the hosted one.
        "images": {"describeForTextModels": False},
        **({"searxng": {"endpoint": search}, "modelRoles": {"web": "web/searxng"},
            "retry": {"fallbackChains": {"web": []}}} if search else {}),
        "setupVersion": 2,
    }
    return json.dumps(conf, indent=2) + "\n"


def build_omp_mcp(member: str, token: str, port: int) -> str:
    """mcp.json: this member's household tools, the same bridge and headers
    build_opencode_config gives opencode."""
    return json.dumps({"mcpServers": {"alfred": {
        "type": "http", "url": f"http://127.0.0.1:{port}/mcp",
        "headers": {"X-Alfred-User": member, "X-Alfred-Token": token}}}}, indent=2) + "\n"


PROGRAMMER_AGENT = "alfred-programmer.md"


def programmer_coders(cfg: dict) -> list[str]:
    """The members who write code themselves (`members[].codes`): member ids."""
    return [m["id"] for m in cfg.get("members") or [] if isinstance(m, dict) and m.get("codes") and m.get("id")]


def programmer_persona(agent_md: str, codes: bool) -> str:
    """The Programmer's instructions for one member. For somebody who writes
    code, the sections of alfred-programmer.codes.md take the place of the ones
    with the same heading; the rest -- git, security, deploys -- is one text."""
    if not codes:
        return agent_md
    variant = (ROOT / "deploy/host/opencode/alfred-programmer.codes.md").read_text(encoding="utf-8")
    renamed = {"Never narrate your own work": "What you show"}
    split = lambda text: re.split(r"^(?=## )", text, flags=re.M)
    title = lambda part: part[3:].split("\n", 1)[0].strip()
    new = {title(p): p for p in split(variant) if p.startswith("## ")}
    out, used = [], set()
    for part in split(agent_md):
        name = renamed.get(title(part), title(part)) if part.startswith("## ") else ""
        used.add(name)
        out.append(new[name].rstrip() + "\n\n" if name in new else part)
    if set(new) - used:
        raise DeployError(f"alfred-programmer.codes.md replaces sections alfred-programmer.md does not have: "
                          f"{', '.join(sorted(set(new) - used))}")
    return "".join(out)


def alfred_mcp_usage() -> list[str]:
    """`create_branch <project> <name> [--base …]`, one line a household tool,
    read from the MCP server's own source so it is never behind it."""
    import ast
    tree = ast.parse((ROOT / "services/alfred-mcp/alfred_mcp/server.py").read_text(encoding="utf-8"))
    lines = []
    for f in tree.body:
        if not isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                or not any(ast.unparse(d).startswith("mcp.tool") for d in f.decorator_list):
            continue
        names = [a.arg for a in f.args.args if a.arg != "ctx"]
        need = len(names) - len(f.args.defaults)
        lines.append(" ".join([f.name] + [f"<{n}>" for n in names[:need]]
                              + [f"[--{n} …]" for n in names[need:]]))
    return lines


def build_omp_persona(agent_md: str) -> str:
    """The Programmer's prompt for omp: OpenCode's agent file without its front
    matter, plus how omp spells the household's tools. OpenCode offers them as
    tools; omp puts them behind a shell command, and a turn that was not told
    so spent two of its three minutes looking for them (2026-12-24)."""
    body = re.sub(r"\A---\n.*?\n---\n+", "", agent_md, flags=re.S)
    return body.rstrip() + "\n\n" + (
        "## The household's tools are shell commands here\n\n"
        "`list_projects`, `create_branch`, `commit_changes` and the rest of the household's tools\n"
        "named above are run in `bash` as `mcp-alfred <tool>`. These are all of them; do not look\n"
        "for them or ask for their `--help` first:\n\n```\n"
        + "\n".join(f"mcp-alfred {line}" for line in alfred_mcp_usage())
        + "\n```\n\nQuote an argument with spaces. For a long text, "
        "pass everything as JSON on stdin: `mcp-alfred <tool> -j - <<'EOF'`.\n"
        "You start inside the conversation's project when it is checked out: begin with the\n"
        "files the request is about, not with `list_projects`.\n")


def build_omp_guard(workspace: str, improve: str, member: str, home: str) -> str:
    """guard.json for omp's guard extension (deploy/host/omp/guard.ts).

    The same fence OpenCode is given in build_opencode_config, in the shape the
    guard reads: PROGRAMMER_SHELL, which OpenCode's globs are rendered from, and
    the directories its `external_directory` block allows. One source, two
    harnesses. *member* is how the guard knows another member's container.
    """
    allow = []
    if workspace:
        allow.append(f"{workspace.rstrip('/')}/{member}")
    if improve:
        allow.append(improve.rstrip("/"))
    allow.append("/tmp")
    return json.dumps({"shell": PROGRAMMER_SHELL, "allow": allow, "system": OMP_GUARD_SYSTEM,
                       "home": home, "member": member}, indent=2) + "\n"


def build_opencode_config(member: str, token: str, port: int,
                          workspace: str = "", improve: str = "",
                          fallback: dict | None = None) -> str:
    """`opencode.json` for one member's `opencode serve`.

    Deliberately a file of this stack's own, pointed at by OPENCODE_CONFIG,
    rather than an edit to ~/.config/opencode/opencode.json. That one belongs
    to whoever uses opencode at this keyboard -- it is their editor, and a
    deploy that rewrites it changes somebody's tools underneath them. opencode
    loads the global file first and this one over it, so their settings still
    apply and only the household's additions are ours.

    All this carries is the MCP block: where that member's bridge is, and the
    token that opens it. The agent's prompt is a separate file in the same
    directory, because a prompt inside JSON is a prompt nobody will edit. The
    provider credentials are in neither -- opencode reads those from its
    environment, so nothing here holds a household key.

    It also settles the permissions, and that is not a convenience. opencode's
    default for a directory outside the session's own is to **ask**, and there
    is nobody here to answer: the person is in a chat, that prompt has no UI
    there, and the turn waits for a reply that can never come. Measured -- a
    turn stalled at `asking permission=external_directory` and was still
    stalled five minutes later having printed nothing, which is exactly what
    "Alfred Programador is not doing anything" looks like from a chair.

    So the member's own checkout root is allowed outright and everything else
    keeps opencode's default. Narrower than it sounds: it is the one directory
    the broker checks that member's projects out into, it is already the
    session's working directory, and what guards it is the agent's tools map
    and the broker -- never a prompt nobody can see.
    """
    conf = {
        "$schema": "https://opencode.ai/config.json",
        "mcp": {
            "alfred": {
                "type": "remote",
                # Loopback: the bridge publishes on 127.0.0.1 and this
                # member's opencode runs on the same host. What is behind the
                # port is one person's code and files.
                "url": f"http://127.0.0.1:{port}/mcp",
                "enabled": True,
                "headers": {
                    "X-Alfred-User": member,
                    "X-Alfred-Token": token,
                },
            }
        },
        # Globs, not prefixes: opencode matches these as patterns, and the root
        # itself is not covered by the one that ends in `/*`.
        #
        # `/tmp` is here because the work needs it and nobody can be asked for
        # it. Offering a local preview -- which this agent is told to do for
        # anything with a page -- means starting a server and putting its log
        # somewhere, and `nohup … > /tmp/x.log` is what any shell does. It got
        # as far as "opencode stopped to ask permission for /tmp/*" and stopped
        # there. A scratch directory every build on earth writes to is not the
        # thing worth a prompt that cannot be answered.
        #
        # This list stays short on purpose. What is *not* here still fails
        # loudly through HomeCore's `permission.asked` branch, which is the
        # point: a Programmer reaching for /etc or another member's checkout
        # should stop and say so, and it can only do that while the list of
        # directories it may take for granted is one somebody read.
        "permission": {
            # Git that *changes* something goes through the broker or not at
            # all. The prompt has said so since this shipped and the agent did
            # it anyway: asked to merge, it ran `git checkout master && git
            # merge` in a shell, fast-forwarded the trunk, and the broker's
            # `merge` -- which refuses a dirty tree, refuses a diverged trunk,
            # aborts on conflict and merges `--no-ff` -- then found nothing to
            # do and reported success. Every one of those guards was bypassed
            # by a tool the agent already had.
            #
            # Reading is left alone: `git log`, `git diff`, `git show` and
            # `git status` are how it answers "what is on this branch", and
            # nothing about them can lose work. Only the verbs that move a ref,
            # write a commit or talk to a remote are refused, and the refusal
            # names the tool to use instead -- a denial the agent cannot act on
            # is one it will work around.
            # The catch-all goes **first**. opencode resolves these by walking
            # the entries and letting the last match win, so with `*` written
            # last it decided everything: `git checkout master` was evaluated
            # against this block and came back `action.pattern=* action=allow`,
            # and the agent merged the trunk by hand anyway. Measured, after
            # writing it the other way round and watching it not fire.
            # Every pattern is wrapped in `*`, and that is the difference
            # between a rule and a suggestion. These match the whole command
            # line, so a pattern anchored at `git ` covers only the spelling
            # that happens to start with it: `cd proyecto && git checkout
            # master`, `git -C /srv/proyecto merge alfred/x`, `env git push`,
            # `/usr/bin/git commit -m x` and `sh -c 'git reset --hard'` all
            # walk past it into the catch-all. The measured bypass -- `git
            # checkout master && git merge` -- was caught only because it
            # happened to be typed with git first, and an agent told to work
            # around a refusal will not type it that way twice.
            #
            # The cost is that a `grep 'git push' README.md` is refused too.
            # That is the right side to be wrong on: a denial the agent can
            # rephrase, against a guard that would otherwise be spelling-deep.
            "bash": dict(PROGRAMMER_BASH_RULES),
            # Everything not granted below is *refused*, not asked about. An
            # ask has nobody to answer it here, so HomeCore can only abort the
            # turn -- and a self-improvement investigation that had already
            # made a worktree and read forty files died on one glance at the
            # live config. A refusal comes back to the agent as a tool error
            # it can explain or work around, which is at least as loud. First,
            # because the last matching entry wins.
            "external_directory": {"*": "deny"} | ({
                f"{workspace.rstrip('/')}/{member}": "allow",
                f"{workspace.rstrip('/')}/{member}/*": "allow",
            } if workspace else {}) | ({
                # The self-improvement pipeline's folder (docs/self-improvement.md):
                # the redacted inbox, repos.json, and `work/`, where a fix
                # request's worktrees are made by `improve start` -- code, not
                # the agent's git, which the block above refuses. The live
                # checkouts it branches from are not here, and are refused.
                f"{improve.rstrip('/')}": "allow",
                f"{improve.rstrip('/')}/*": "allow",
            } if improve else {}) | {
                "/tmp": "allow",
                "/tmp/*": "allow",
            },
        },
    }
    # The local model the Programmer falls back to when OpenCode Go is out
    # (opencode_fallback). A provider block of this stack's own, the one kind
    # this file writes: it carries an address on this machine and no key.
    # The portal names `home/<model>` on a turn only when Go refused.
    if fallback:
        conf["provider"] = {fallback["provider"]: {
            "npm": "@ai-sdk/openai-compatible",
            "name": "This house (local)",
            # The key by reference: opencode fills {env:...} from the
            # provider credentials file, so this file still holds none.
            "options": {"baseURL": f"http://127.0.0.1:{fallback['port']}/v1",
                        "apiKey": f"{{env:{OPENCODE_FALLBACK_KEY_ENV}}}"},
            "models": {fallback["model"]: {
                "name": f"{fallback['model']} (local)",
                "tool_call": True,
                "limit": {"context": fallback["context"], "output": 16384},
            }},
        }}
    return json.dumps(conf, indent=2) + "\n"


def build_leak_guard(cfg: dict) -> str:
    """hashes.json for the code broker's leak check (code_broker/leaks.py).

    What no commit an assistant makes may carry: every credential in the env
    files and every login, e-mail and phone in the portal's user store -- the
    publish gate's own values (publish_check.py) -- as salted SHA-256 hashes, so
    the broker can recognise them without being given them. A phone is also
    hashed as its digits alone, the way the broker reads one out of a line. The
    salt is new every deploy.
    """
    import hashlib as _h  # noqa: PLC0415
    import secrets as _s  # noqa: PLC0415
    import publish_check  # noqa: PLC0415
    paths = base_paths(cfg) or {}
    envs = [ROOT / "secrets" / "smart-home-bot.env"]
    if paths.get("config"):
        envs.append(Path(paths["config"]) / "smart-home-bot.env")
    values = {**publish_check.env_values(envs),
              **publish_check.user_values(str(paths.get("state") or ""))}
    salt = _s.token_hex(16)
    items: dict[str, str] = {}
    for value, label in values.items():
        forms = {value}
        digits = re.sub(r"\D", "", value)
        if "phone" in label and len(digits) >= 7:
            forms.add(digits)
        for form in forms:
            items[_h.sha256((salt + form).encode("utf-8")).hexdigest()[:32]] = label
    return json.dumps({"salt": salt, "items": items}) + "\n"


def build_portal_dashboard(cfg: dict, plugins: list | None = None) -> str:
    """The portal's own dashboard, as JSON the portal reads at runtime.

    Three groups, and they answer three different questions:

    * **basic** -- what somebody opens on purpose, most weeks.
    * **advanced** -- real services, but plumbing or occasional: the broker's
      dashboard when a sensor goes quiet, the admin page when something needs
      changing.
    * **extensions** -- everything this repository does not deploy. A
      household's own services arrive here, whether declared by a plugin or
      typed into the admin page as a custom service, and they are marked so
      that a tile which is nobody's responsibility here looks like one.

    The tier is declared in `deploy/manifest.yml` beside the service, so adding
    a service is one line and the dashboard follows -- rather than a list here
    that somebody has to remember. `tier: none` means no tile at all: the
    assistants answer through the portal and the proxies are plumbing.

    `title` and `description` here are English, and are a *fallback*. The
    portal looks each tile up by `name` in the shared catalogue first, so a
    house running in French gets French tiles without the deployer knowing
    which locale anybody chose. An extension has no catalogue entry and keeps
    whatever the household typed, which is the right answer for a name the
    household invented.

    Two kinds of link, and the difference decides `lan_only`.

    A service the portal *serves* -- declared `portal_path:` in the manifest --
    is linked by that path. Those reach the house from outside, because the VPS
    forwards the portal and the portal forwards them, so whether one is house
    only is the household's `house_only:` answer and nothing else.

    Everything else is linked by address and port, and is house only whatever
    anybody says. The VPS runs one proxy, it forwards to `home-core` and
    nothing else, and these addresses are private to the house network. A
    dashboard offering those from a phone on mobile data would be offering a
    row of connection timeouts, so the portal hides them when `_at_home()` is
    false rather than drawing links it knows are dead.
    """
    manifest = load_yaml(MANIFEST)
    manifest["_plugins"] = plugins or []
    services = cfg.get("services") or {}

    def enabled(name):
        return (services.get(name) or {}).get("enabled", True)

    lan_only_keys = set(house_only_apps(cfg).split(",")) - {""}
    groups = {"basic": [], "advanced": [], "extensions": []}

    for name, spec in all_services(manifest, cfg).items():
        conf = services.get(name) or {}
        tier = spec.get("tier", "none")
        # A household may move a service's tile between the two wall groups
        # (`services.<name>.tier`), never onto or off the wall: a service the
        # manifest gives no tile has no page to put there.
        if tier in ("basic", "advanced") and conf.get("tier") in ("basic", "advanced"):
            tier = conf["tier"]
        if tier not in ("basic", "advanced") or not enabled(name):
            continue
        port_key = next((k for k in ("port", "web_port", "dashboard_port")
                         if isinstance(conf.get(k), int)), None)
        if not port_key:
            continue
        path = spec.get("portal_path")
        if path:
            # A page carried by a house-only mount is refused off the house
            # network, so its tile is house only too -- offering it from a
            # phone on mobile data would offer a 404.
            mounted_house_only = any(m.get("house_only", True) is not False
                                     for m in spec.get("mounts") or [])
            url = path
            lan_only = mounted_house_only or HOUSE_ONLY_APPS.get(name) in lan_only_keys
        else:
            address = browsable_address(cfg, spec.get("role", "hub"))
            # `tile_path:` is the path on that service's *own* port, for the
            # ones whose root is not a page. faster-whisper and home-voice are
            # FastAPI apps: `/` is a 404 and `/docs` is what a person can read.
            # A tile that 404s is worse than no tile, because it reads as the
            # service being down -- which is exactly the question somebody
            # opens it to answer.
            url = f"http://{address}:{conf[port_key]}{spec.get('tile_path', '')}"
            lan_only = True
        groups[tier].append({
            "name": name,
            "title": spec.get("title") or name,
            "description": (spec.get("description") or "").strip().split(".")[0],
            "icon": spec.get("icon") or "\N{LINK SYMBOL}",
            "url": url,
            "lan_only": lan_only,
            # Not whether a child *may* open it -- the admin page has its own
            # password for that -- but whether it belongs on their wall.
            "adults": bool(spec.get("adults")),
            # The household's answer, from `services.<name>.menu` -- which of
            # its services sit in the Alfred app's Apps menu is theirs to say,
            # the same as `house_only:`. Nothing is in a menu by default.
            "menu": tile_menu(conf, f"services.{name}"),
            "source": "system",
        })

    # A household's own services. Two ways in, and both are theirs rather than
    # this repository's, which is the whole point of the group.
    #
    # `lan_only` is the household's to declare here, and defaults to false --
    # the opposite of the system tiles above. This stack knows where it put its
    # own services and can tell you they are not published; it knows nothing
    # about a URL somebody typed, and guessing "house only" about a link to
    # something on the public internet would hide it for no reason.
    for plugin in plugins or []:
        for tile in (plugin["doc"].get("tiles") or []):
            # Refused, not skipped. A plugin that declares a tile and gets a
            # blank wall has no way to find out why, and a `tiles:` block is
            # the plugin author saying they want a square.
            for field in ("name", "href"):
                if not tile.get(field):
                    raise DeployError(
                        f"plugin {plugin['name']}: a tile has no {field}")
            groups["extensions"].append({
                "name": tile["name"], "title": tile["name"],
                "description": tile.get("description", ""),
                "icon": tile_icon(tile.get("icon")),
                # Against the config, like everything else a plugin writes:
                # `{hosts.hub.address}` in an href is the point of the block.
                "url": interpolate(tile["href"], cfg),
                "lan_only": bool(tile.get("lan_only")),
                "adults": bool(tile.get("adults")),
                "menu": tile_menu(tile, f"plugin {plugin['name']}"),
                "source": f"plugin:{plugin['name']}"})
    for custom in (cfg.get("custom_services") or []):
        if not custom.get("name") or not custom.get("url"):
            continue
        groups["extensions"].append({
            "name": custom["name"], "title": custom.get("title") or custom["name"],
            "description": custom.get("description", ""),
            "icon": tile_icon(custom.get("icon")),
            "url": custom["url"], "lan_only": bool(custom.get("lan_only")),
            "adults": bool(custom.get("adults")),
            "menu": tile_menu(custom, f"custom_services {custom['name']}"),
            "source": "custom"})

    for rows in groups.values():
        rows.sort(key=lambda r: r["title"].lower())
    return json.dumps({"groups": groups, "generated_by": "deploy/deploy.py"},
                      ensure_ascii=False, indent=2) + "\n"


def build_family_directory(cfg: dict) -> str:
    """The household, as JSON the portal reads at request time.

    The family directory is the assistant's answer to "who lives here" -- names,
    birthdays, who is whose parent -- and it was filled in by hand, in a second
    place, against a page that already knows all of it. Two records of one
    household drift, and the one that drifts is the one nobody is looking at:
    a member renamed on the admin page kept the old name in every answer the
    assistant gave.

    So the admin page is the source and this is the copy, regenerated on every
    deploy. Keyed on the member's *folder*, because that is what the rest of
    the portal keys a person on -- the tasks nicknames, the share, the finance
    dashboard -- and a directory keyed on anything else is a fifth thing to
    join.

    What is *not* here is as deliberate: the facts and notes a household or an
    assistant adds ("Colegio", "takes a pill at 7") have no field on the admin
    page and are not invented here. They live in the directory's own tables
    and this file does not mention them, so regenerating it cannot remove them.
    """
    people = []
    by_id = {str(m.get("id") or "").strip(): m for m in (cfg.get("members") or [])}
    timezone = (cfg.get("site") or {}).get("timezone", "UTC")
    for mid in member_ids(cfg):
        member = by_id.get(mid)
        if member is None:
            continue
        # Relationships resolve to the other person's folder, the same key this
        # file is indexed by. Stored against member ids on the admin page,
        # because that is what is stable; joined here, once, so nothing
        # downstream has to know both.
        relations = {}
        for other_id, term in (member.get("relationships") or {}).items():
            other = by_id.get(str(other_id).strip())
            if other is not None and str(term or "").strip():
                relations[share_folder(other)] = str(term).strip()
        people.append({
            "person": share_folder(member),
            "member": mid,
            "display_name": str(member.get("display_name") or mid),
            "birthdate": str(member.get("birthdate") or ""),
            "timezone": timezone,
            "locale": str(member.get("locale") or ""),
            "admin": bool(member.get("admin")),
            "active": bool(member.get("active", True)),
            # One line each, the way the profile page takes them.
            "interests": [h.strip().lstrip("-").strip()
                          for h in str(member.get("hobbies") or "").splitlines()
                          if h.strip().lstrip("-").strip()],
            "notes": str(member.get("notes") or "").strip(),
            "relations": relations,
            # The family chat: who is in the Parents group, and the number its
            # SMS fallback dials.
            "parents": bool(member.get("parents")),
            "phone": str(member.get("phone") or "").strip(),
        })
    return json.dumps({"people": people, "groups": family_chat_groups(cfg),
                       "generated_by": "deploy/deploy.py"},
                      ensure_ascii=False, indent=2) + "\n"


def app_family_directory(cfg: dict) -> str:
    """The family chat's directory as the phone app carries it, built into
    each APK so a phone with no data can still text the family and recognise
    a family SMS. The same shape as the portal's /family-chat/api/directory
    (login ids, `g:<id>` threads), so the app reads either the same way; the
    app refreshes it from there whenever it is online.

    Household data: written only into the build's staging copy of the app
    sources, never into this repository.
    """
    logins = portal_logins(cfg)
    by_id = {str(m.get("id") or "").strip(): m for m in (cfg.get("members") or [])}
    people = []
    for mid, member in by_id.items():
        if mid and member.get("active", True) and mid in logins:
            people.append({"login": logins[mid], "member": mid,
                           "name": str(member.get("display_name") or mid),
                           "phone": str(member.get("phone") or "").strip(),
                           "parents": bool(member.get("parents"))})
    groups = [{"id": g["id"], "thread": "g:" + g["id"], "name": g["name"],
               "members": [logins[m] for m in g["members"] if m in logins]}
              for g in family_chat_groups(cfg)]
    return json.dumps({"me": None, "people": people,
                       "groups": [g for g in groups if g["members"]],
                       "built_at": int(time.time())},
                      ensure_ascii=False, indent=2) + "\n"


def family_chat_groups(cfg: dict) -> list[dict]:
    """The family chat's groups, by member id: `family` (every active member)
    and `parents` (the active members with the Parents box) -- the same two the
    phones' ntfy topics are, so they follow the members instead of being
    stored -- then the household's own from `family_chat.groups`. A member
    who is gone or inactive is dropped from every group, and a group left with
    nobody in it is dropped too."""
    active = [str(m.get("id") or "").strip() for m in (cfg.get("members") or [])
              if str(m.get("id") or "").strip() and m.get("active", True)]
    parents = [str(m.get("id")).strip() for m in (cfg.get("members") or [])
               if str(m.get("id") or "").strip() in active and m.get("parents")]
    groups = [{"id": "family", "name": "Family", "preset": True, "members": active}]
    if parents:
        groups.append({"id": "parents", "name": "Parents", "preset": True, "members": parents})
    for g in ((cfg.get("family_chat") or {}).get("groups") or []):
        gid = str(g.get("id") or "").strip()
        members = [m for m in (g.get("members") or []) if m in active]
        if gid and gid not in ("family", "parents") and members:
            groups.append({"id": gid, "name": str(g.get("name") or gid)[:40], "members": members})
    return groups


def build_member_profile(cfg: dict, member: dict) -> str:
    """One member's USER.md, from what the admin page knows about them.

    Seeds the assistant's workspace on that member's first boot and never
    overwrites it after -- the assistant's own copy evolves in conversation,
    and a deploy must not reset what a person has taught it.
    """
    by_id = {m["id"]: m for m in (cfg.get("members") or [])}
    lines = ["# User Profile", "", "## Basic Information", ""]
    lines.append(f"- **Name**: {member.get('display_name', member['id'])}")
    if member.get("birthdate"):
        lines.append(f"- **Birthdate**: {member['birthdate']}")
    lines.append(f"- **Timezone**: {(cfg.get('site') or {}).get('timezone', 'UTC')}")
    lines.append(f"- **Language**: {member.get('locale', 'en')}")
    lines += ["", "## Home Context", ""]
    if member.get("admin"):
        lines.append("- **Role in household**: administrator of the house")
    relations = member.get("relationships") or {}
    named = [(by_id[other]["display_name"], rel)
             for other, rel in relations.items() if other in by_id and rel]
    if named:
        lines += ["", "## Family", "",
                  "| Name | Relationship |", "|------|--------------|"]
        for name, rel in named:
            lines.append(f"| {name} | {rel} |")
    if member.get("hobbies"):
        lines += ["", "## Topics of Interest", ""]
        for hobby in str(member["hobbies"]).splitlines():
            hobby = hobby.strip().lstrip("-").strip()
            if hobby:
                lines.append(f"- {hobby}")
    if member.get("notes"):
        lines += ["", "## Special Instructions", "", str(member["notes"]).strip()]
    lines.append("")
    return "\n".join(lines)


def allow_env_keys(config_json: str, keys: list[str]) -> str:
    """Add keys to `tools.exec.allowedEnvKeys` in a nanobot config.

    A skill's generated code reads its service's address out of the
    environment, and the exec tool only passes through what this list names --
    so without it a plugin's skill runs, finds nothing, and reports the service
    as down. Additive only: the list is a security boundary (it is what keeps
    the room-facing assistant from holding per-member credentials) and a
    contribution may extend it, never rewrite it.
    """
    if not keys:
        return config_json
    doc = json.loads(config_json)
    exec_block = doc.setdefault("tools", {}).setdefault("exec", {})
    allowed = exec_block.setdefault("allowedEnvKeys", [])
    for key in keys:
        if key not in allowed:
            allowed.append(key)
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


# There is no local image service any more. `services/z-image` drew on the
# house's own GPU behind a `z-image:` model prefix that this function
# recognised and turned into an endpoint; it was removed on 2026-09-08 and the
# prefix went with it, because a prefix naming a container nothing starts
# exports an address that refuses every connection.
#
# `docs/local-generation.md` keeps the measurements and says what a future one
# would have to re-add: **two halves in two files**, a catalogue entry in
# `admin/models.py` and the prefix here. They were two literals that had to
# agree, and `admin/test_models.py` existed to catch them drifting apart.


STUDIO_IMAGE_SLOTS = {"image_normal": "studio:flux3_klein", "image_high": "studio:minimax_h3_image_pruned"}


def image_model_env(cfg: dict) -> dict:
    """What the drawing skills read, from the two image roles in the config.

    Only the house's own Studio draws (`studio:<model>`). Hosted image models
    were an option until December 2026, when Together stopped serving them; a
    role still naming one exports nothing, so the skill says it has no model
    rather than posting to a door that will refuse it.
    """
    models = ((cfg.get("assistant") or {}).get("models") or {})
    env = {}
    # Per role, not once: the two roles can sit on different providers, and
    # nothing says they must agree. A single endpoint variable would send the
    # good one to the cheap model or the reverse, and either way the setting on
    # the admin page would be a lie.
    for role, prefixed, bare in (
            ("image_normal", "IMAGE_MODEL", "IMAGE_API_MODEL"),
            ("image_high", "IMAGE_MODEL_HIGH", "IMAGE_API_MODEL_HIGH")):
        value = models.get(role, "")
        if not value:
            continue
        # A studio slot with nowhere to send it -- the Studio off, no
        # `dns.studio` (the portal then answers "not configured"), or no
        # `dns.portal` -- exports nothing, so the skill says it has no model.
        portal = str((cfg.get("dns") or {}).get("portal") or "").strip()
        if not value.startswith("studio:") or not (studio_url(cfg) and portal):
            continue
        # The Studio drew everything on Z-Image until December 2026; a slot that
        # still says so means "the Studio", at that slot's quality.
        value = STUDIO_IMAGE_SLOTS[role] if value == "studio:z_image" else value
        env[prefixed] = value
        # `studio:<model>`: the house's own Studio draws it, through the one
        # queue on its card (docs/home-studio.md). Reached through the portal,
        # which forwards it as the member the assistant serves -- so the
        # picture lands in that person's default project, and no assistant
        # holds a key that could act as anyone else.
        env[bare] = value.split(":", 1)[1]
        port = ((cfg.get("services") or {}).get("home-core") or {}).get("port", 21001)
        env["IMAGE_API_URL" if role == "image_normal" else "IMAGE_API_URL_HIGH"] = (
            f"https://{portal}:{port}/studio/v1/images/generations")
    return env


# The token a shipped prompt uses to name the household's language. Doubled
# braces so it cannot collide with the single-brace `{...}` interpolation the
# manifest uses, and so it is obvious in prose that it is a placeholder.
HOUSEHOLD_LANGUAGE_TOKEN = "{{HOUSEHOLD_LANGUAGE}}"


def household_language(cfg: dict) -> str:
    """The household's language, named the way its own speakers name it.

    `es` -> `Español`, from that locale's own `_meta.name`. The endonym rather
    than the code because this goes into a prompt: "answer in Español" is
    unambiguous to a model in a way that "answer in es" is not, and a small
    model reading an English system prompt and English instructions will
    otherwise answer in English -- which is what qwen3.5:9b did on the first
    three notifications it served.
    """
    locale = str(((cfg.get("locale") or {}).get("default") or "en")).strip()
    catalogue = ROOT / "i18n" / f"{locale}.json"
    try:
        return json.loads(catalogue.read_text(encoding="utf-8"))["_meta.name"]
    except (OSError, ValueError, KeyError):
        # A locale with no catalogue is still a language; naming it by code is
        # worse than nothing only if it is empty, and it is not.
        return locale


def apply_household_language(text: str, cfg: dict) -> str:
    """Fill in HOUSEHOLD_LANGUAGE_TOKEN. A no-op for text that has none."""
    if HOUSEHOLD_LANGUAGE_TOKEN not in text:
        return text
    return text.replace(HOUSEHOLD_LANGUAGE_TOKEN, household_language(cfg))


# The engines a harness may drive: each is reached through the variables the
# assistants already carry for it, so the harness never names an address of its
# own. `llamacpp:` is the llama.cpp router, which cloud.openai_compatible points
# at. A hosted provider is not here: the harness runs unattended, and OpenCode
# in particular must never be reached that way (see CLAUDE.md).
HARNESS_ENGINES = {
    "ollama": ("${OLLAMA_URL}/v1", "${OLLAMA_API_KEY}", True),
    "llamacpp": ("${OPENAI_COMPATIBLE_URL}/v1", "${OPENAI_COMPATIBLE_API_KEY}", False),
    "openai-compatible": ("${OPENAI_COMPATIBLE_URL}/v1", "${OPENAI_COMPATIBLE_API_KEY}", False),
}


def harness_settings(harness: dict, cfg: dict) -> dict:
    """`assistant.harness` as nanobot's `agents.defaults.harness`.

    `enabled` sends a member's own background tasks to pi, which runs the models
    picked for the sub-agent and the powerful sub-agent -- never OpenCode Go
    ones: `allow_go`, the exception that let pi call Go, was withdrawn on
    2026-09-26 and is ignored if a config still has it. `model` is an optional
    override, written like `assistant.models` (`ollama:gemma4:e4b`), and must
    then be a local engine.
    """
    enabled = bool(harness.get("enabled"))
    # `long_tasks` sends turns labelled `long` there too, instead of planning
    # them in the chat.
    out = {"enabled": enabled, "engine": "pi", "longTasks": bool(harness.get("long_tasks"))}
    model = str(harness.get("model") or "").strip()
    if model:
        prefix, sep, name = model.partition(":")
        if not sep or prefix not in HARNESS_ENGINES or not name:
            raise DeployError(
                f"assistant.harness.model is {model!r}: an override has to be a local model -- "
                f"{', '.join(p + ':<model>' for p in HARNESS_ENGINES)}. Leave it empty and pi "
                "runs the sub-agent models picked on the Models page.")
        base, key, reasoning = HARNESS_ENGINES[prefix]
        out.update(baseUrl=base, model=name, apiKey=key, reasoning=reasoning)
        context = ollama_context(cfg, "ollama")
        if prefix == "ollama" and context:
            out["contextWindow"] = int(context)
    for k in ("timeout_s", "max_nudges", "keep_workdirs"):
        if harness.get(k) is not None:
            out["".join(w if i == 0 else w.capitalize() for i, w in enumerate(k.split("_")))] = int(harness[k])
    return out


def apply_site_timezone(config_json: str, cfg: dict) -> str:
    """Write `site.timezone` into a nanobot config's `agents.defaults.timezone`.

    The assistants read their zone from their own config, and the shipped file
    says Etc/UTC; nothing wrote the household's in. So every schedule they
    keep ran on UTC: the morning greeting, `0 7 * * *`, arrived at 04:00 in
    Santiago every day (found 2026-09-26), and so did "remind me at 9" set
    through the cron tool. An unknown zone is left alone rather than written:
    nanobot would refuse to register a schedule with it.
    """
    tz = str((cfg.get("site") or {}).get("timezone") or "").strip()
    if not tz:
        return config_json
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(tz)
    except Exception:                                    # noqa: BLE001
        return config_json
    doc = json.loads(config_json)
    defaults = doc.setdefault("agents", {}).setdefault("defaults", {})
    if defaults.get("timezone") == tz:
        return config_json
    defaults["timezone"] = tz
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


# nanobot's model fields and the field naming each one's provider.
MODEL_PROVIDER_FIELDS = {
    "modelPowerful": "providerPowerful", "subagentModel": "subagentProvider",
    "planModel": "planProvider", "planStepModel": "planStepProvider",
    "heartbeatModel": "heartbeatProvider", "classifierModel": "classifierProvider",
    "visionModel": "visionProvider"}


def name_shipped_providers(defaults: dict) -> None:
    """Give every model the shipped file names without a provider the one that
    file runs on, before `assistant.models` moves the default.

    nanobot reads a missing provider as "the default one". That is right in the
    file as shipped and wrong the moment `everyday` goes to another provider:
    each name the site config does not set then follows it to an account that
    may not serve it. One place, for the roles, the professions and the rescue.
    """
    home = defaults.get("provider")
    if not home:
        return
    for field, provider_field in MODEL_PROVIDER_FIELDS.items():
        if defaults.get(field) and not defaults.get(provider_field):
            defaults[provider_field] = home
    for role, model in (defaults.get("modelProfiles") or {}).items():
        if model and not role.startswith("_"):
            by_role = defaults.setdefault("providerProfiles", {})
            by_role[role] = by_role.get(role) or home
    raw = defaults.get("modelFallback")
    if raw:
        named = [{"model": e, "provider": home} if isinstance(e, str)
                 else {"provider": home, **e}
                 for e in (raw if isinstance(raw, list) else [raw]) if e]
        defaults["modelFallback"] = named if isinstance(raw, list) else named[0]


def apply_model_choices(config_json: str, cfg: dict) -> str:
    """Write `assistant.models` into a nanobot config, returning the new text.

    The site config is where a model is chosen, and this is what makes that
    true: without it the choice lives in the assistant's own config.json, which
    the admin page does not manage and a person editing it would have to know
    exists in two places (the per-member one and the house one).

    Only the keys the site config names are touched. Anything else in the file
    — every `_comment`, the provider blocks, the whole bake-off record — is
    left exactly as it was, because that file is also documentation.

    `ollama:<name>` selects the local provider for that role; a bare name is an
    OpenCode Zen model. The provider has to move with the model or the request
    goes to the wrong endpoint with the wrong key.
    """
    models = ((cfg.get("assistant") or {}).get("models") or {})
    # The Programmer's local model is lent to the Private chat and nothing
    # else while its card is the Studio's: a chat role on it would queue every
    # ordinary turn behind the Studio's jobs. On a card of its own
    # (`own_card`, 2026-12-19) it is always up, and the household moved the
    # small background roles there (notifications, events, heartbeat, titles,
    # documents) to retire the model that served them.
    own_card = bool((opencode_fallback(cfg) or {}).get("own_card"))
    for role, value in models.items():
        if role != "private" and not own_card and isinstance(value, str) \
                and split_model(value)[1] == PROGRAMMER_LOCAL_PROVIDER:
            raise SystemExit(f"assistant.models.{role} is {value!r}: the Programmer's "
                             "local model is lent to the Private chat only, unless it has "
                             "a card of its own (cloud.opencode.fallback.own_card).")
    effort = ((cfg.get("assistant") or {}).get("reasoning_effort") or {})
    # Both, not just the models: a household that only names thinking levels
    # still has a setting that has to reach the container, and returning here
    # on an empty `models` dropped it on the floor.
    if (not models and not effort and not (cfg.get("assistant") or {}).get("routing")
            and not (cfg.get("assistant") or {}).get("harness")):
        return config_json

    doc = json.loads(config_json)
    defaults = doc.setdefault("agents", {}).setdefault("defaults", {})
    name_shipped_providers(defaults)
    # A provider block for every local instance the file does not already
    # carry. `ollama` and `ollama_vision` are in the shipped files, read from
    # the environment; any other instance is added here with its address
    # outright -- it holds no credential, and a new ${VAR} per instance would
    # be a compose change per instance.
    for inst in ollama_instances.serving(cfg):
        provider = ollama_instances.provider_of(inst["id"])
        if provider in ("ollama", "ollama_vision") or provider in (doc.get("providers") or {}):
            continue
        doc.setdefault("providers", {})[provider] = {
            "apiKey": "ollama", "apiBase": f"{ollama_instance_url(cfg, inst)}/v1"}
    profiles = defaults.setdefault("modelProfiles", {})
    providers = defaults.setdefault("providerProfiles", {})

    split = split_model

    # The roles that are not profiles: they name a model field directly.
    #
    # `subagent` and `subagent_powerful` are here because they were not, and
    # the gap was invisible until a household moved providers: everything in
    # `assistant.models` went to together.ai and the sub-agents kept the
    # shipped OpenCode Go default, because the site config had no key for
    # them. Every background task -- a cron reminder, the morning summary,
    # memory consolidation -- went on calling the provider the household had
    # just left, and the setting that looked like it covered the assistant
    # covered five of its eight routes.
    # A sub-agent follows the model it is a sub-agent *of*, unless the
    # household says otherwise. `subagent` inherits `everyday`,
    # `subagent_powerful` inherits `powerful`.
    #
    # These two exist because they did not, and the gap was invisible: a
    # household moved to together.ai, every role in `assistant.models` went
    # with them, and the sub-agents kept the shipped default -- so every
    # background task, every cron reminder, the morning summary and memory
    # consolidation went on calling the provider they had just left. Adding
    # the keys made that *settable*. Inheriting makes it right by default,
    # which is the version that survives the next move: a household that
    # changes `everyday` and does not think about sub-agents no longer has to.
    #
    # An explicit value still wins, and blank is how you ask to inherit -- so
    # "the long or complex kind, on a bigger model" stays one line of config
    # and is not the only way to be correct.
    for key, model_field, provider_field in (
            ("everyday", "model", "provider"),
            ("powerful", "modelPowerful", "providerPowerful"),
            ("subagent", "subagentModel", "subagentProvider"),
            ("planner", "planModel", "planProvider"),
            ("plan_steps", "planStepModel", "planStepProvider"),
            # The heartbeat's decision turn. Unset inherits the agent's
            # model, which is what it did before it had a key -- so a
            # household that never names one is unchanged.
            ("heartbeat", "heartbeatModel", "heartbeatProvider"),
            ("classifier", "classifierModel", "classifierProvider")):
        value = str(models.get(key) or "").strip()
        if not value and key in SUBAGENT_INHERITS:
            value = str(models.get(SUBAGENT_INHERITS[key]) or "").strip()
        if value:
            name, provider = split(value)
            defaults[model_field] = name
            defaults[provider_field] = provider
    # The retired powerful sub-agent: taken out of the file too, or the shipped
    # config.json's own value would go on answering complex background tasks.
    defaults.pop("subagentModelPowerful", None)
    defaults.pop("subagentProviderPowerful", None)

    if "vision" in models:
        name, provider = split(models["vision"])
        defaults["visionModel"] = name
        defaults["visionProvider"] = provider

    # Thinking, per role. `assistant.reasoning_effort` is a map of role -> the
    # value nanobot should send, and it exists because the setting nanobot had
    # was per *provider*: turning thinking off for notification triage would
    # have turned it off for the professions too.
    #
    # The case it was added for: a reasoning model asked to triage six
    # notifications spends thousands of tokens thinking, hits the cap and
    # returns EMPTY content with `finish_reason: "length"`. The turn does not
    # fail -- it silently says nothing, which reaches the family as an
    # assistant that stopped noticing things. Measured on Qwen3.6-35B-A3B:
    # unset and "low" both produced an empty answer, "none" produced clean
    # JSON. "low" is worse than unset, not better.
    #
    # Three fields carry a role. `everyday` reaches the default turn -- ordinary
    # chat and the sub-agents, which are neither a Profession nor `powerful`.
    # It had nowhere to go until loop.py grew `reasoning_effort_default`; before
    # that an entry here was silently dropped, which is why the note below still
    # warns about roles that reach no turn.
    if effort.get("powerful"):
        defaults["reasoningEffortPowerful"] = str(effort["powerful"])
    if effort.get("everyday"):
        defaults["reasoningEffortDefault"] = str(effort["everyday"])
    # The heartbeat has its own key because it has its own code path: it does
    # not go through the agent loop, so neither of the two above reaches it.
    if effort.get("heartbeat"):
        defaults["heartbeatReasoningEffort"] = str(effort["heartbeat"])
    if effort.get("classifier"):
        defaults["classifierReasoningEffort"] = str(effort["classifier"])
    # Sub-agents: background work nobody waits on, so it may think harder than
    # the chat turn that started it (2026-12-13). Unset, none is sent and the
    # model uses its own default. A rescue keeps the rescue model's.
    if effort.get("subagent"):
        defaults["subagentReasoningEffort"] = str(effort["subagent"])
    else:
        defaults.pop("subagentReasoningEffort", None)
    # The planner: unset, it plans at the everyday effort.
    if effort.get("planner"):
        defaults["planReasoningEffort"] = str(effort["planner"])
    else:
        defaults.pop("planReasoningEffort", None)
    # `assistant.routing` is the turn classifier's rules -- see
    # services/nanobot/nanobot/household/classify.py and docs/routing.md. Written
    # whole, in the camelCase the config file speaks, so a key the site config
    # drops falls back to nanobot's own default rather than to a stale value.
    routing = (cfg.get("assistant") or {}).get("routing")
    if isinstance(routing, dict):
        defaults["routing"] = {
            "".join(w if i == 0 else w.capitalize() for i, w in enumerate(k.split("_"))): v
            for k, v in routing.items()
        }
    # `assistant.harness`: background tasks on pi (services/nanobot/nanobot/
    # harness/pi_runner.py) instead of nanobot's own loop. Written whole every
    # deploy, so switching it off here switches it off in every container.
    harness = (cfg.get("assistant") or {}).get("harness")
    if isinstance(harness, dict):
        defaults["harness"] = harness_settings(harness, cfg)

    # How many tokens of conversation history a turn may carry. Unset, nanobot
    # budgets from contextWindowTokens (65,536) minus the output reserve, which
    # is ~57k -- roughly double what this engine can cache.
    #
    # Measured 2026-09-10 on qwen3.6-35b-a3b: a prompt under ~28k tokens is
    # retained and a repeat turn costs ~2-3s; above ~30k nothing is retained
    # and every turn pays full prefill (~21s at 29k). It is a cliff, not a
    # slope, so the budget is worth setting deliberately rather than leaving to
    # a default that was chosen for a different constraint.
    #
    # The shared prompt head is ~9.1k, so a history budget of 16k lands a turn
    # near 25k -- inside the cliff with room for the per-turn tail.
    ctx_limit = ((cfg.get("assistant") or {}).get("context_block_limit"))
    if ctx_limit:
        defaults["contextBlockLimit"] = int(ctx_limit)

    # Only roles the assistant actually routes. `loop.py` applies a profile's
    # effort when that profile is in its model roster, so an entry for
    # `everyday`, a sub-agent or a misspelt profession reaches no turn -- and
    # writing it anyway would put a key in the rendered config that describes
    # nothing, which is the same "setting that never arrives" the warning
    # beside it exists to prevent. The model loop above already drops rather
    # than writes for exactly this reason; this now matches it.
    per_profile = {role: str(value) for role, value in effort.items()
                   if role != "powerful" and value and role in profiles}
    if per_profile:
        existing = dict(defaults.get("reasoningEffortProfiles") or {})
        existing.update(per_profile)
        defaults["reasoningEffortProfiles"] = existing

    # A chain, not a name: the household's choice first, then the internal list.
    # One fallback shares its fate with the model it rescues -- see
    # OUTAGE_FALLBACKS for the outage that proved it.
    #
    # Anything a role already uses is dropped from the *internal* list. During
    # an outage the whole house swings onto these at once, so pointing two
    # roles at one name concentrates exactly the load this is meant to spread.
    # The household's own entries are kept even when a role names them:
    # `check_fallback_model` refuses only the one every role names, because a
    # local `everyday` model is still the offline rescue for every hosted role
    # -- and dropping it here would turn that accepted setting into no
    # fallback at all, silently.
    #
    # The internal list extends the household's choice; it does not stand in for
    # one nobody made. `check_fallback_model` returns early on an empty value
    # and its own error text offers "leave it empty for no fallback", so a house
    # that cleared the setting has said something -- and the list is only known
    # to be reachable *because* that check proved the configured fallback is a
    # hosted model on this gateway. Appending these to a house whose roles run
    # on `ollama:` would send its turns to a hosted gateway nobody chose.
    if "fallback" in models:
        _raw = models["fallback"]
        _wanted = [str(v).strip()
                   for v in (_raw if isinstance(_raw, list) else [_raw])
                   if str(v or "").strip()]
        # The Zen extras belong to the *first* entry's provider, for the reason
        # the paragraph above gives: they are three bare names only that
        # gateway routes. A chain whose first entry is local gets them only if
        # some later entry is on Zen, and then only after it.
        # `titles` and `documents` are read by home-core and Paperless, never
        # by this assistant, so they are no role's rescue to protect.
        in_use = {split_model(str(v))[0] for k, v in models.items()
                  if k not in ("fallback", "titles", "documents")
                  and str(v or "").strip()}
        # The internal list is a property of *OpenCode Zen* -- three bare names
        # that gateway routes. Appended to a fallback on any other provider
        # they are three guaranteed 404s on the end of every exhausted ladder,
        # sent to an endpoint that has never heard of them. That is the failure
        # the paragraph above describes for `ollama:`, and it stopped being
        # hypothetical the moment `check_fallback_model` learned to accept a
        # fallback on another provider: a house on together.ai got
        # `[..., "deepseek-v4-flash", "glm-5.3-flash", "qwen3.8-flash"]` posted
        # to api.together.xyz.
        _first_zen = next((v for v in _wanted
                           if split_model(v)[1] == "custom"), None)
        # Every entry carries its provider, OpenCode Zen's included. nanobot
        # gives a bare name the *default* provider, so "bare means Zen" held
        # only while `everyday` was on Zen: once it moved to Anthropic, the Zen
        # rescues (and the extras below) were all posted to the Anthropic
        # account they were there to outlive, and the night it ran out of
        # credit (2026-12-24) no hosted rescue answered. Nothing below may
        # write a bare name again.
        chain, seen = [], set()
        for entry in _wanted:
            ename, eprov = split_model(entry)
            # The Zen extras ride behind the first Zen entry and nowhere else.
            extras = (OUTAGE_FALLBACKS
                      if eprov == "custom" and entry == _first_zen else ())
            for candidate in ((ename, *extras) if ename else ()):
                # One name on two hosts is two rescues.
                if not candidate or (candidate, eprov) in seen:
                    continue
                if candidate != ename and candidate in in_use:
                    continue
                seen.add((candidate, eprov))
                chain.append({"model": candidate, "provider": eprov})
        # A cross-provider entry is routed to that provider's own client, which
        # this config file has to declare or there is no client to build. The
        # rescue path walks past what it cannot build rather than raising --
        # correct at 3am, useless as a deploy-time answer -- so the failure was
        # silent: `nanobot-house` omits together_ai on purpose (it holds as few
        # credentials as it can), got a `together:` fallback written into it
        # anyway, and during a real OpenCode Go outage logged "Fallback provider
        # together_ai is not configured in this process" and answered the room
        # with an error. A fallback that cannot be built is a decorative
        # declaration, and this package fails those at deploy time.
        declared = set(doc.get("providers") or {})
        # Declared further down, from the same question (programmer_local_roles).
        if programmer_local_roles(cfg):
            declared.add(PROGRAMMER_LOCAL_PROVIDER)
        for entry in chain:
            # A fragment with no provider section is not a config to judge, and
            # Zen is what such a one has always meant.
            if entry["provider"] == "custom" and "providers" not in doc:
                continue
            if entry["provider"] not in declared:
                raise DeployError(
                    f"assistant.models.fallback runs on {entry['provider']}, "
                    f"which this assistant's config does not declare.\n"
                    f"    It would be written in and never built, so the "
                    f"rescue would be skipped at the moment it is needed.\n"
                    f"    Add a {entry['provider']!r} provider block (and pass "
                    f"its credential to that container), or name a fallback on "
                    f"one of: {', '.join(sorted(declared)) or 'nothing'}."
                )
        if chain:
            # One entry stays one entry: the schema takes either shape.
            defaults["modelFallback"] = chain[0] if len(chain) == 1 else chain
        else:
            defaults.pop("modelFallback", None)

    # Every profession this config declares, rather than a list here that has
    # to be remembered. `doctor` and `legal` shipped in `modelProfiles` and
    # were absent from the four names this loop used to carry, so they were
    # unsettable from the site config and silently kept whatever the file said
    # -- the same shape of gap as the sub-agents above, and found the same way.
    #
    # Driven by the target file, so the house instance (which declares no
    # professions) gets none written into it, and a profession added to a
    # config is settable without editing this function.
    for role in sorted(profiles):
        if role in models:
            name, provider = split(models[role])
            if role == "private" and not is_local_provider(provider):
                # The private chat's promise is that only this machine answers
                # (docs/private-space.md). A hosted model here would break it
                # silently, so the deploy refuses rather than writing it.
                raise SystemExit(f"assistant.models.private is {models[role]!r}, which is not a "
                    "model on this machine. It must be an `ollama:`, "
                    "`ollama-<id>:` or `programmer-local:` model.")
            profiles[role] = name
            providers[role] = provider

    # A key that is neither a direct field nor a profession this config knows
    # about reaches no container. Said out loud rather than dropped: a setting
    # that never arrives is worse than one never changed, and a typo in a
    # profession name is exactly how you get one.
    # `titles` and `documents` reach home-core and Paperless through
    # `{derived.*}`, never this config -- known so they do not read as typos.
    # `subagent_powerful` is retired and ignored, and still known: a config
    # written before 2026-09-24 has it, and that is not a typo.
    known = set(profiles) | {"everyday", "powerful", "subagent", "planner", "plan_steps",
                             "subagent_powerful", "vision", "fallback",
                             "heartbeat", "classifier", "titles", "documents"}
    unknown = sorted(k for k in models
                     if k not in known and not k.startswith("image_"))
    # Only on an instance that serves professions at all. The house one
    # declares none on purpose -- it is a room speaker, not a workspace -- so
    # warning there would list every profession on every deploy, and a warning
    # that always fires is one people learn to scroll past.
    if unknown and profiles:
        out.warn(f"assistant.models names {', '.join(unknown)}, which this "
                 f"assistant's config has no field or profession for -- the "
                 f"setting will not reach it.")

    # The same question for thinking levels, and the same answer. A role here
    # only reaches a turn through one of two routes: `powerful`, or a
    # profession this config declares -- `agent/loop.py` reads a profile's
    # effort only when that profile is in its roster. `everyday`, a sub-agent,
    # or a misspelt profession is written into the file and read by nothing.
    # `everyday` and `heartbeat` reach a turn too since 2026-09-09, through
    # `reasoningEffortDefault` and `heartbeatReasoningEffort` above -- so
    # naming them is not a dead setting, and warning about it on every deploy
    # was the always-firing warning this function is careful to avoid.
    dead_effort = sorted(k for k in effort
                         if k not in ("powerful", "everyday", "heartbeat", "classifier", "subagent", "planner")
                         and k not in profiles and effort[k])
    if dead_effort and profiles:
        out.warn(f"assistant.reasoning_effort names {', '.join(dead_effort)}, "
                 f"which is neither `powerful` nor a profession this "
                 f"assistant declares -- the setting will not reach a turn.")

    # Everyday Alfred's local model (cloud.everyday_local): the provider that
    # reaches it on the assistants' network, and `localFirst`, which sends an
    # everyday or planner turn there while it answers and to the cloud model
    # while it does not (it is stopped whenever somebody else wants the card).
    # Unset, both are taken out, so the file cannot keep pointing at a server
    # nothing runs any more.
    local = everyday_local(cfg)
    if local:
        provider = {"apiKey": "${EVERYDAY_LOCAL_API_KEY}",
                    "apiBase": f"http://{EVERYDAY_LOCAL_CONTAINER}:{EVERYDAY_LOCAL_PORT}/v1"}
        if local["sampling"]:
            # Sent over the assistant's own temperature (0.1, near-greedy):
            # Qwen4 loops on that and wants its card's sampling (2026-12-07).
            provider["extraBody"] = local["sampling"]
        doc.setdefault("providers", {})[EVERYDAY_LOCAL_PROVIDER] = provider
        defaults["localFirst"] = {"provider": EVERYDAY_LOCAL_PROVIDER, "model": local["served"],
                                  "roles": local["roles"], "contextWindowTokens": local["context"],
                                  "reasoningEffort": local["effort"]}
    else:
        (doc.get("providers") or {}).pop(EVERYDAY_LOCAL_PROVIDER, None)
        defaults.pop("localFirst", None)

    # The Programmer's local model, when the Private chat is on it: the
    # provider that reaches its LAN gate from the assistants' network. The gate
    # checks the key before it starts anything, then starts the model and waits
    # for the card. Taken out otherwise, like everyday_local above.
    if programmer_local_roles(cfg):
        fb = opencode_fallback(cfg)
        if not fb:
            raise SystemExit("assistant.models.private is on programmer-local:, but "
                             "cloud.opencode.fallback sets no local model.")
        if fb["lan"] == "off":
            raise SystemExit("assistant.models.private is on programmer-local:, which is "
                             "reached through its LAN gate; set cloud.opencode.fallback.lan "
                             "to demand (or reserved).")
        hub = container_address(cfg, "hub", "the Programmer's local model")
        sampling = {"temperature": 1.0, "top_p": 0.95, "top_k": 20, "min_p": 0.0}
        if "presence_penalty" in fb["omp_sampling"]:
            sampling["presence_penalty"] = fb["omp_sampling"]["presence_penalty"]
        doc.setdefault("providers", {})[PROGRAMMER_LOCAL_PROVIDER] = {
            "apiKey": "${PROGRAMMER_LOCAL_API_KEY}",
            "apiBase": f"http://{hub}:{OPENCODE_FALLBACK_LAN_PORT}/v1",
            # Qwen4's own sampling, over the assistant's near-greedy 0.1, on
            # which it loops (docs/everyday-local.md, 2026-12-07).
            "extraBody": sampling,
        }
    else:
        (doc.get("providers") or {}).pop(PROGRAMMER_LOCAL_PROVIDER, None)

    # A month of two models side by side (`assistant.rotation`): each
    # conversation gets one arm, every turn of it the same one, and the usage
    # report says which. `assistant.models` keeps naming the role's single
    # model -- the one a turn with no conversation gets -- so nothing else
    # that reads it has to learn about lists.
    rotation = rotation_arms(cfg, profiles)
    if rotation:
        defaults["modelRotation"] = {role: [{"model": n, "provider": p} for n, p in arms]
                                     for role, arms in rotation.items()}
    else:
        defaults.pop("modelRotation", None)

    # The fallback check above, for every other role. A role on a provider this
    # file does not declare is written in and fails on every turn: on
    # 2026-09-26 `everyday` moved to NanoGPT and the room assistant, whose
    # config lists fewer providers on purpose, would have been deployed green
    # with a model it could not reach. Refused here, where someone is looking.
    declared = {k for k in (doc.get("providers") or {}) if not k.startswith("_")}
    # The fields that name a provider: `provider`, `providerPowerful`, and the
    # `<role>Provider` ones. Not every `provider*` key -- `providerRetryMode`
    # is a retry policy, not a place to send a turn.
    named = {key: val for key, val in defaults.items()
             if isinstance(val, str) and val
             and (key in ("provider", "providerPowerful") or key.endswith("Provider"))}
    named.update({f"providerProfiles.{k}": v for k, v in (defaults.get("providerProfiles") or {}).items()
                  if isinstance(v, str) and v})
    named.update({f"modelRotation.{role}[{i}]": arm["provider"]
                  for role, arms in (defaults.get("modelRotation") or {}).items()
                  for i, arm in enumerate(arms)})
    # Only a file that lists its providers can be held to them; every shipped
    # config does, and a fragment without the section is not a config to judge.
    missing = sorted({(v, k) for k, v in named.items() if v not in declared and v != "auto"}
                     ) if "providers" in doc else []
    if missing:
        raise DeployError(
            "this assistant's config does not declare "
            + ", ".join(sorted({v for v, _ in missing}))
            + f", but {', '.join(k for _, k in missing)} would run on it.\n"
            f"    Every turn on it would fail. Add the provider block (and pass its "
            f"credential to that container), or choose a model on one of: "
            f"{', '.join(sorted(declared)) or 'nothing'}.")

    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


ROTATION_ROLES = ("everyday", "planner", "powerful")
# The professions home-core has personas for (home-core/local/personas/).
KNOWN_PROFESSIONS = ("programmer", "teacher", "designer", "doctor", "legal", "architect")


def rotation_arms(cfg: dict, professions=()) -> dict[str, list[tuple[str, str]]]:
    """`assistant.rotation`, checked: {role: [(model, provider), ...]}, two or
    more different arms per role. A role is `everyday`, `planner` or one of
    this assistant's professions (`designer`...); anything else would be
    written in and read by nothing."""
    raw = (cfg.get("assistant") or {}).get("rotation") or {}
    if not isinstance(raw, dict):
        raise SystemExit("assistant.rotation is a map of role -> list of models")
    out = {}
    for role, models in raw.items():
        if role not in ROTATION_ROLES and role not in professions:
            if role not in KNOWN_PROFESSIONS:
                raise SystemExit(f"assistant.rotation.{role}: not a role that can rotate "
                                 f"(everyday, planner or a profession)")
            continue    # an assistant without that profession (the room one): not its setting
        if not isinstance(models, list):
            raise SystemExit(f"assistant.rotation.{role}: a list of two or more models")
        arms = [split_model(str(m)) for m in models if str(m or "").strip()]
        if len(arms) < 2 or len(set(arms)) != len(arms):
            raise SystemExit(f"assistant.rotation.{role}: two or more different models")
        out[role] = arms
    return out


def immich_url(cfg: dict) -> str:
    """`services.immich.url` without a trailing slash, or "" when it is off."""
    block = (cfg.get("services") or {}).get("immich") or {}
    if not block.get("enabled", False):
        return ""
    return str(block.get("url") or "").strip().rstrip("/")


def apply_service_wiring(config_json: str, wiring: dict, cfg: dict) -> str:
    """Switch a nanobot config's skills and settings with another service.

    A skill pointed at a service nobody deployed is worse than an absent one.
    It is not merely inert: `build_skills_summary` lists skills without
    filtering on whether their environment is met, so a skill's name and its
    whole description still enter every prompt -- marked unavailable, and
    inviting the agent to try it, apologise, and spend a turn. Blanking the base URL does not help either,
    because the compose files supply it with a `:-` default and that form
    substitutes for an empty value as well as an unset one.

    So the switch is `disabledSkills`, and it is driven from the site config
    rather than from a person remembering. `home-search` off puts `searxng` and
    `vane` back on that list; on takes them off it *and* sets
    `tools.web.search.provider`, because leaving the provider at its schema
    default is what sends every ordinary lookup off the LAN -- the one thing
    running your own instance was for.

    `disable_mcp` is the same idea one level out, for a capability that is a
    *server* rather than a skill. An MCP entry left in the config is not inert
    either: nanobot connects to it at startup, and one pointed at a service the
    household never switched on is a failed connect on the path of every
    message -- this house measured 37s a message on exactly that, with the log
    saying only "failed to connect ... will retry next time". Off means the
    entry is removed from `tools.mcpServers` entirely rather than blanked,
    because a URL built from an unset `${TOKEN}` is still a URL and is still
    dialled.
    """
    if not wiring:
        return config_json

    doc = json.loads(config_json)
    services = cfg.get("services") or {}
    changed = False

    for service, rules in wiring.items():
        # `.get("enabled", True)` for the same reason every other enabled test
        # in this file uses it: a block with no `enabled:` key -- the shape the
        # admin page's services form writes -- is deployed, so the wiring has
        # to agree that the service is on rather than disabling the skills that
        # talk to a service that is running.
        #
        # `enabled_default: false` is for a feature that is off until a
        # household writes the block -- one that connects to something it
        # runs elsewhere, where "no block" can only mean "we have none".
        on = bool((services.get(service) or {}).get(
            "enabled", rules.get("enabled_default", True)))
        skills = list(rules.get("disable_skills") or [])
        if skills:
            defaults = doc.setdefault("agents", {}).setdefault("defaults", {})
            disabled = list(defaults.get("disabledSkills") or [])
            before = list(disabled)
            if on:
                disabled = [s for s in disabled if s not in skills]
            else:
                disabled += [s for s in skills if s not in disabled]
            if disabled != before:
                defaults["disabledSkills"] = disabled
                changed = True

        # The other direction: skills this service *replaces*. On, they are
        # disabled, because two tools for the same lamp is not a spare -- the
        # model calls both. An older skill's description that says "use this,
        # not the other one" sends the turn down both paths and the lamp gets
        # two commands. Off, they come back, so a house without the newer
        # service keeps the older one working.
        replaced = list(rules.get("replaces_skills") or [])
        if replaced:
            defaults = doc.setdefault("agents", {}).setdefault("defaults", {})
            disabled = list(defaults.get("disabledSkills") or [])
            before = list(disabled)
            if on:
                disabled += [s for s in replaced if s not in disabled]
            else:
                disabled = [s for s in disabled if s not in replaced]
            if disabled != before:
                defaults["disabledSkills"] = disabled
                changed = True

        # An MCP server the household did not ask for. Removed rather than
        # left with an empty token, for the reason in the docstring: nanobot
        # dials whatever is listed.
        for server in (rules.get("disable_mcp") or ()) if not on else ():
            node = doc.get("tools")
            servers = node.get("mcpServers") if isinstance(node, dict) else None
            if isinstance(servers, dict) and server in servers:
                servers.pop(server)
                changed = True

        for dotted, value in (rules.get("set") or {}).items() if on else ():
            node = doc
            *parents, leaf = dotted.split(".")
            for part in parents:
                node = node.setdefault(part, {})
            if node.get(leaf) != value:
                node[leaf] = value
                changed = True

    if not changed:
        return config_json
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


_NANOBOT_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _interpolate_keeping_env_refs(value, cfg: dict):
    """`interpolate()`, leaving nanobot's own `${VAR}` references alone.

    An MCP entry is written in nanobot's config language, where `${HOMECORE_USER_ID}`
    is resolved by each assistant from its own environment -- which is how one
    entry carries a different member's identity in every container. The
    deployer's `{services.x.port}` uses the same braces, so without the mask
    `{HOMECORE_USER_ID}` would be looked up in the site config and refused.
    """
    if isinstance(value, dict):
        return {k: _interpolate_keeping_env_refs(v, cfg) for k, v in value.items()}
    if isinstance(value, list):
        return [_interpolate_keeping_env_refs(v, cfg) for v in value]
    if not isinstance(value, str):
        return value
    refs: list[str] = []

    def stash(match: re.Match) -> str:
        refs.append(match.group(0))
        return f"\x00{len(refs) - 1}\x00"

    out = interpolate(_NANOBOT_ENV_REF.sub(stash, value), cfg)
    return re.sub("\x00(\\d+)\x00", lambda m: refs[int(m.group(1))], out)


def add_plugin_mcp_servers(config_json: str, servers: dict, cfg: dict) -> str:
    """Add the MCP servers plugins contribute to one assistant config.

    An entry goes in only while the plugin service that answers it is switched
    on -- the `disable_mcp` rule in `apply_service_wiring`, from the other side:
    nanobot dials whatever is listed, and a server nobody deployed is a failed
    connect on the path of every message.

    A plugin adds a server; it never replaces one. A name the config already
    has is an error rather than an overwrite, because the entry it would replace
    is one this package ships and documents.
    """
    if not servers:
        return config_json
    doc = json.loads(config_json)
    services = cfg.get("services") or {}
    changed = False
    for name, entry in servers.items():
        svc = entry.get("service")
        if not bool((services.get(svc) or {}).get("enabled", True)):
            continue
        existing = ((doc.get("tools") or {}).get("mcpServers") or {})
        if name in existing:
            raise DeployError(
                f"plugin {entry.get('plugin')} contributes MCP server {name!r}, which "
                f"this assistant's config already has. A plugin adds a server; it "
                f"does not replace one -- rename it.")
        doc.setdefault("tools", {}).setdefault("mcpServers", {})[name] = \
            _interpolate_keeping_env_refs(dict(entry.get("config") or {}), cfg)
        changed = True
    if not changed:
        return config_json
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


ASSISTANT_DEFAULT_NAME = "Alfred"
_ASSISTANT_NAME_RE = re.compile(r"\bAlfred\b")


def apply_assistant_name(text: str, cfg: dict) -> str:
    """Rename the assistant in one file's contents.

    Case-sensitive and word-bounded, which is what makes this safe to run over
    source as well as prose: the capitalised `Alfred` is only ever the
    assistant's name, while the lowercase one is a path (`alfred/documents`) and
    an image (`alfred-nanobot`). Renaming those would move every file the
    assistant has saved for somebody and break the image the compose files
    name. `\b` also leaves an identifier like `AlfredThing` alone, and every
    function in the portal is `_alfred_*` anyway.
    """
    name = str((cfg.get("site") or {}).get("assistant_name")
               or ASSISTANT_DEFAULT_NAME).strip()
    if not name or name == ASSISTANT_DEFAULT_NAME:
        return text
    return _ASSISTANT_NAME_RE.sub(lambda m: name, text)


# Settings added after the first release. A config written before one existed
# must keep deploying: the manifest interpolates these names, and a missing key
# is a hard failure there -- so without this, every existing install stops
# deploying the day it pulls the commit that added the setting, with an error
# about a key its own config had no reason to carry.
#
# The value here is the old behaviour, not the recommended one. Anything that
# should make somebody choose belongs in home-stack.example.yml with a comment,
# where a new install will read it.
CONFIG_DEFAULTS = {
    "site.assistant_name": ASSISTANT_DEFAULT_NAME,
    # One resolver for the portal container to ask directly. Empty is the
    # shipped state and means "whatever the host hands out", which is right for
    # almost every house -- but it has to be *present*, because the manifest
    # exports `HOMECORE_RESOLVER: "{site.resolver}"` unconditionally and
    # `interpolate()` raises on a path the config has not got. Without this
    # line every config written before the setting existed fails
    # `deploy home-core` on "config has no 'site.resolver'", which is the
    # decorative-declaration failure in reverse: a setting nobody asked for
    # stopping a deploy of the service it belongs to.
    "site.resolver": "",
    # The household's own LAN, in CIDR. It is what tells the assistants' SSRF
    # check that `192.168.88.14` is the camera in the hall rather than
    # somewhere they are being steered into reaching.
    #
    # Empty is the shipped state and means "no exemption": every private range
    # stays blocked, which is the safe direction and what a household that
    # never sets this already gets. What it replaces is a literal
    # `192.168.1.0/24` in the nanobot config -- a shipped guess at somebody's
    # network, wrong here by one octet, and the same mistake as a default that
    # names a host. A range that is not yours is not a safety net; it is an
    # exemption granted to a network you do not own.
    "site.lan_cidr": "",
    # How long kept camera recordings stay on disk. 0 is never delete and is
    # what ships: these are `backup: bulk`, which `home-stack backup` skips
    # from any archive, so an off-box mirror is the only other copy and
    # switching this on before that mirror is known to work deletes the sole
    # copy of everything past the cutoff.
    "services.home-cameras.recording_retention_days": 0,
    # What the clip reviewer bins unwatched, which kinds it bins even when the
    # model hedged, and which detector tags beyond people and animals keep a
    # clip regardless. These are clip_review.py's own defaults, written here so
    # a household can reach them; each can narrow the bin and never widen it.
    "services.home-cameras.review_delete_kinds": "bug,clock,light,static,weather",
    "services.home-cameras.review_trust_over_hedge": "clock",
    "services.home-cameras.review_keep_tags": "",
    # Where Home Assistant actually is, for households that do not run it in
    # this stack. Empty means "there isn't one", which is the shipped state.
    #
    # It exists because the assistants' MCP entry for Home Assistant was the
    # literal `http://homeassistant.home:8123/mcp_server/sse`, and a
    # `.home` alias is precisely what the "Names are for people" rule in
    # CLAUDE.md forbids for internal traffic. Inside the container that name is
    # NXDOMAIN, so every message paid a failed MCP connect -- measured at 37
    # seconds on this house, before a word reached the model -- and the log said
    # `failed to connect ... will retry next message` rather than naming the
    # cause. A voice turn that has to answer in a room took two minutes.
    #
    # A base URL, not a full endpoint: the `/mcp_server/sse` path stays in the
    # nanobot config next to the thing that knows it, so a value set here can
    # never be "shorter than the default" in the way NANOBOT_URL once was.
    "services.homeassistant.url": "",
    # True, not the example's false: before this setting the reservation was
    # unconditional, so an install already running the camera wall has a GPU.
    #
    # The admin page is for the household, on the household's network -- so
    # every interface, not loopback. Loopback was briefly the default and it
    # was the wrong trade: it made the page unreachable from the sofa, and the
    # answer to "who may open this" is not "only somebody already shelled into
    # the hub".
    #
    # What actually keeps it off the internet is two things, and neither is
    # this line. The proxy has no route to it -- asserted by
    # `admin_is_not_proxied()`, because that is the boundary that matters and
    # it is one Caddyfile edit away from not being true. And on a normal
    # install the hub sits behind the household's own router.
    #
    # A machine with a public address is the case that does not hold, and this
    # package cannot tell one from the outside, so `warn_admin_exposure()` says
    # what it is on every deploy and the example config says to use 127.0.0.1
    # plus `ssh -L` there. See docs/admin.md.
    "services.admin.bind": "0.0.0.0",
    # The PHP entry page had no config key at all -- a literal 8081 in its
    # compose file and in both of its checks. An install that predates the key
    # keeps the number it is already serving on, because `setdefault` never
    # moves a port under a running container; only a fresh config gets 21004.
    "services.home-core.entry_port": 8081,
    "services.home-cameras.gpu": True,
    "services.faster-whisper.device": "cuda",
    "services.faster-whisper.compute_type": "float16",
    "services.faster-whisper.model": "large-v3-turbo",
    # The engine behind the speech-to-text port. whisper is what every config
    # written before the setting had.
    "services.faster-whisper.engine": "whisper",
    # Which card, when on cuda. `all` is what the compose file said before it
    # had a setting, so an upgrade changes nothing.
    "services.faster-whisper.gpu_device": "all",
}


# Services that have been renamed, old name -> new. A config written before the
# rename keeps its old block; the manifest only knows the new name, so without
# this the service reads as absent and silently deploys with defaults.
SERVICE_RENAMES = {"home-web": "home-core"}


def apply_service_renames(cfg: dict) -> None:
    """Move a renamed service's config block onto its new name."""
    services = cfg.get("services")
    if not isinstance(services, dict):
        return
    for old, new in SERVICE_RENAMES.items():
        if old in services and new not in services:
            services[new] = services.pop(old)
            out.warn(f"config: services.{old} is now services.{new}; "
                     f"using it under the new name")


# Services added to the manifest after a config was written. `CONFIG_DEFAULTS`
# deliberately refuses to invent a service block that is not there -- "a service
# that is not in this config at all is not a service this deploy will touch" --
# which is right for a *setting* and wrong for a whole new service: an upgrade
# would fail --check-contract on a port for something it has never heard of and
# does not want.
#
# So a new service arrives switched off, with the values it would need if
# somebody switched it on. Nothing deploys until they do.
NEW_SERVICES = {
    "registry": {"enabled": False, "host": "hub", "port": 21040},
    # Off, and it matters more than for most: `.get("enabled", True)` would
    # otherwise deploy an 18 GB CUDA image onto a card for a household that
    # upgraded past 2026-09-28 and never asked for a studio.
    "home-studio": {"enabled": False, "host": "compute", "port": 21035, "gpu": True,
                    "gpu_device": "0", "idle_s": 600, "mem_limit": "36g", "foreign_mb": 1500,
                    "house_only": True},
    # Off, but present: both nanobot units interpolate
    # `{services.home-search.port}` and `.vane_port` unconditionally, so a
    # config written before home-search existed would fail to deploy the
    # assistants -- not just the service nobody asked for.
    "home-search": {"enabled": False, "host": "compute",
                    "port": 21032, "vane_port": 21033},
    # Same shape, same reason: the per-member assistants now interpolate
    # `{services.n8n.port}` unconditionally to build NANOBOT_N8N_BASE_URL, so a
    # config predating the n8n block -- or one the admin services form rewrote
    # to a bare `{enabled: false}` -- dies on "config has no 'services.n8n.port'"
    # while deploying the assistants, not while deploying n8n.
    "n8n": {"enabled": False, "port": 21061},
    # On, unlike the three above, because that is what the example ships and
    # `.get("enabled", True)` is what every enabled test in this file reads --
    # so a config predating this block already deploys the unit. Without the
    # rest of the block it deploys it against nothing: the unit interpolates
    # `{services.crawl4ai.port}`, and the whole run dies on "config has no
    # 'services.crawl4ai.port'" before a single service is touched.
    "crawl4ai": {"enabled": True, "host": "compute", "port": 11235},
    # Off: a board nobody asked for. The assistants' wiring reads the block.
    "tracker": {"enabled": False, "host": "hub", "port": 21036},
    # Off, like the board: a project is its folder until somebody wants a past.
    "git-server": {"enabled": False, "host": "hub", "port": 21037},
}


def add_new_services(cfg: dict) -> None:
    """Fill in a service block an older config predates, key by key.

    Key by key, not whole-block: the admin page's services form writes
    `cfg["services"].setdefault(name, {})` and then only `enabled`, so any save
    of that page turns a brand-new service into `{enabled: ...}` with no host
    and no port. A presence test then declines to fill the rest in, and every
    deploy afterwards dies on `config has no 'services.registry.port'` -- the
    `--check-contract` failure this exists to prevent, arriving by the one
    supported way to switch the service on.
    """
    services = cfg.setdefault("services", {})
    for name, block in NEW_SERVICES.items():
        existing = services.setdefault(name, {})
        for key, value in block.items():
            existing.setdefault(key, value)


def apply_config_defaults(cfg: dict) -> None:
    """Fill in settings this deployer needs that an older config predates."""
    for dotted, value in CONFIG_DEFAULTS.items():
        parts = dotted.split(".")
        node = cfg
        for part in parts[:-1]:
            nxt = node.get(part)
            if not isinstance(nxt, dict):
                # A service that is not in this config at all is not a service
                # this deploy will touch; do not invent it.
                node = None
                break
            node = nxt
        if node is not None:
            node.setdefault(parts[-1], value)


def admin_is_not_proxied(cfg: dict) -> list[str]:
    """The admin page must not be reachable through either proxy.

    This is the boundary that keeps it to the household, rather than the bind
    address: the hub is behind a router, but the proxies are deliberately
    reachable from outside -- that is what they are for -- so a route to 8099
    added to a Caddyfile or to the proxy's own router would hand the docker
    socket, the secrets file and the Deploy button to the internet, with the
    bind address still reading 0.0.0.0 and looking unchanged.

    Checked by reading the files rather than by convention, because a
    convention nobody checks is how it would come back.
    """
    port = str(((cfg.get("services") or {}).get("admin") or {}).get("port", 8099))
    problems = []
    routed = [
        ROOT / "services" / "home-core" / "proxy" / "Caddyfile",
        ROOT / "services" / "proxy" / "server" / "main.py",
        ROOT / "services" / "proxy" / "Caddyfile.snippet",
    ]
    for path in routed:
        # Unreadable is not the same as absent, and neither is a reason to
        # stop. `is_file()` raises on a path this account cannot stat, which
        # took the whole deploy down with a PermissionError out of pathlib --
        # from a *security* check, on every deploy run inside the admin
        # container, because one directory in the staged tree was mode 0700.
        #
        # And skipping it silently would be worse than the crash: this check
        # exists to prove the admin page is not proxied, so "I could not look"
        # has to read as a problem rather than as a pass.
        try:
            if not path.is_file():
                continue
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            problems.append(
                f"{path}: cannot be read ({exc.strerror}), so it is unknown "
                f"whether it routes to the admin port {port}. That page holds "
                f"the docker socket and can deploy; an unverifiable boundary "
                f"is not a passing one.")
            continue
        for n, line in enumerate(lines, 1):
            bare = line.split("#")[0]
            if path.suffix == ".py":
                bare = line.split("#")[0]
            if port in bare and ("proxy_pass" in bare or "reverse_proxy" in bare
                                 or "api_route" in bare or "url =" in bare
                                 or "http://" in bare):
                problems.append(
                    f"{path.relative_to(ROOT)}:{n}: routes to the admin port "
                    f"{port}. The admin page is not proxied -- it holds the "
                    f"docker socket and can deploy, and the proxies answer from "
                    f"outside the house.")
    return problems


def note_vps_unmanaged(cfg: dict) -> None:
    """Say, every deploy, that the VPS exists and is not deployed from here.

    Not a warning: nothing is wrong. It is the one line that keeps a machine
    the household actually runs from quietly falling out of mind because no
    deploy ever mentions it again.
    """
    vps = (cfg.get("cloud", {}).get("vps") or {})
    if not vps.get("enabled") or vps.get("managed", True):
        return
    where = str(vps.get("host") or "").strip() or "the VPS"
    out.sub(f"{where}: enabled, and not deployed from here "
            f"(cloud.vps.managed is false).")
    out.sub("  it needs an account with a shell and docker before this stack "
            "can deploy it; see docs/proxy-home-setup.md.")


def warn_vps_is_elsewhere(cfg: dict, targets: dict) -> None:
    """Say so when `cloud.vps.host` resolves onto this network.

    The VPS is the one machine in this stack that is deliberately not here: it
    terminates the public connection and forwards everything down a tunnel to
    the house. Deploying that proxy onto a machine on the LAN is not a failure
    -- it would work, and report success, and the household's public front door
    would be a box behind their own router.

    It nearly happened. `cloud.vps.host` was a name the local resolver answered
    with a LAN address (a VPN client was intercepting the domain), so the
    deployer's idea of "the VPS" was a Raspberry Pi already running half the
    stack. The only thing that stopped it was that machine's ssh host key not
    matching -- a warning about the wrong subject, in a log, at the wrong end.

    A warning and not a refusal, because a VM on your own network is a listed
    option and somebody may mean exactly that. What it must not be is silent.
    """
    vps = (cfg.get("cloud", {}).get("vps") or {})
    if not vps.get("enabled") or not str(vps.get("host") or "").strip():
        return
    host = str(vps["host"]).strip()
    try:
        resolved = sorted({info[4][0] for info in socket.getaddrinfo(
            host, None, socket.AF_INET, socket.SOCK_STREAM)})
    except OSError:
        return                      # unresolvable is the deploy's problem, not this
    if not resolved:
        return

    def private(addr: str) -> bool:
        try:
            return ipaddress.ip_address(addr).is_private
        except ValueError:
            return False

    here = {str((h or {}).get("address") or "").strip()
            for h in (cfg.get("hosts") or {}).values()}
    clash = sorted(set(resolved) & (here - _LOOPBACK - {""}))
    if clash:
        out.warn(f"cloud.vps.host ({host}) resolves to {', '.join(clash)}, "
                 f"which is already a host in this stack.")
        out.sub("the VPS proxy would be deployed onto a machine that is "
                "already part of the house.")
    elif all(private(a) for a in resolved):
        out.warn(f"cloud.vps.host ({host}) resolves to "
                 f"{', '.join(resolved)}, which is on a private network.")
        out.sub("that is fine for a VM you run yourself, and wrong if this is "
                "meant to be a machine off this network -- a VPN client or a "
                "local resolver answering the name is the usual reason.")


def warn_admin_exposure(cfg: dict, requested: list[str]) -> None:
    """Say, on every deploy, who can reach the admin page.

    Both directions are worth a line. Loopback is the default and an upgrade
    lands on it without asking, so somebody who used to open the page over the
    LAN needs to be told where it went and how to get it back. And 0.0.0.0 is
    a real choice a household may want, but it publishes the docker socket, the
    secrets file and a deploy button to everyone on the network -- if the page
    has never been claimed, the first arrival sets the password -- so it should
    not be a thing you can forget you turned on.
    """
    admin = (cfg.get("services") or {}).get("admin")
    if not isinstance(admin, dict) or not admin.get("enabled", True):
        return
    bind = str(admin.get("bind") or "")
    port = admin.get("port", 8099)

    for problem in admin_is_not_proxied(cfg):
        out.warn(problem)

    if bind in _LOOPBACK:
        if "admin" in requested or "all" in requested:
            out.sub(f"the admin page is on {bind}:{port}, this host only. "
                    f"Reach it with `ssh -L {port}:127.0.0.1:{port} <host>`, "
                    f"or set services.admin.bind to 0.0.0.0 for the LAN.")
    elif "admin" in requested or "all" in requested:
        # Not a warning on its own. On a hub behind a router this is the LAN,
        # which is who the page is for. It is only wrong on a machine with a
        # public address, and nothing here can tell -- so say which it is and
        # let somebody who knows the answer read it.
        out.sub(f"the admin page is on {bind}:{port} -- anyone who can reach "
                f"this machine on the network can open it. That is the "
                f"household, on a hub behind a router.")
        out.sub(f"if this machine has a public address, set "
                f"services.admin.bind to 127.0.0.1 and reach it with "
                f"`ssh -L {port}:127.0.0.1:{port} <host>`.")


def compose_files_for(unit: dict, cfg: dict) -> list[str]:
    """The compose files this unit deploys with, after optional ones are settled.

    An entry may be a plain filename, or `{file: X, when: some.config.path}` for
    an overlay that only applies when that setting is on. The camera wall's GPU
    reservation is the case this exists for: `driver: nvidia` is not a hint, it
    is a hard requirement, and on a machine without one `up` fails outright with
    "could not select device driver". A GPU is an attribute of the box, so it
    cannot live in a file that ships with the service.
    """
    entries = unit.get("compose", "docker-compose.yml")
    if isinstance(entries, str):
        entries = [entries]
    files = []
    # Written here rather than by the caller, so that nothing can ask for this
    # unit's compose files and get a list that does not include one, or one
    # that is older than the config. `--check-contract`, `plan` and `deploy`
    # all arrive through this function, and the generated overlay has to be on
    # disk and current for each of them.
    generated = ensure_generated_compose(unit, cfg)
    if generated:
        entries = list(entries) + [generated]
    for entry in entries:
        if isinstance(entry, str):
            files.append(entry)
            continue
        when = entry.get("when")
        node = cfg
        for part in when.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        if node:
            files.append(entry["file"])
    return files


# Where the last deploy's `paths:` are remembered. In the deploy root on
# purpose: that is the one directory `paths:` cannot move, so the record
# survives the very change it exists to detect.
PATHS_MARKER = ".deployed-paths.json"


def _countable(root: Path) -> tuple[int, list[str]]:
    """(entries this account can see, directories it could not open).

    `Path.rglob` swallows a PermissionError and returns what it managed, so a
    count taken with it is silently short by whatever a service owns -- on a
    real install that is Postgres's data directory, 1858 entries of the thing
    a move most needs to carry. Counting is fine; being unable to say so is
    not.
    """
    seen, blind = 0, []
    for here, dirs, files in os.walk(root, onerror=lambda e: blind.append(
            getattr(e, "filename", str(root)))):
        seen += len(dirs) + len(files)
    return seen, blind


# The five names under `paths:`. Anything else there is not a path -- today
# that is `by_host:`, and enumerating the block without knowing the difference
# is how a role override became a directory somebody tried to create.
PATH_KINDS = ("config", "state", "media", "backups", "plugins")


def base_paths(cfg: dict) -> dict:
    """`paths:` with the per-role overrides taken out."""
    return {k: v for k, v in (cfg.get("paths") or {}).items() if k in PATH_KINDS}


def paths_for_role(cfg: dict, role: str) -> dict:
    """*cfg* as the machine behind *role* sees it.

    `paths:` is one set of directories for the whole stack, which is right
    until a role is a machine with different disks. Moving `state` onto a
    second disk on the hub told every other role to use that path too -- and
    the VPS, which has no such disk and runs one proxy, failed its deploy on
    `mkdir -p /mnt/data/...`. It was correct to fail; it was wrong to have been
    asked.

    `paths.by_host.<role>` overrides any of the five for services on that role.
    Absent, every role shares the one set, which is the single-machine install
    and stays exactly as it was.
    """
    over = ((cfg.get("paths") or {}).get("by_host") or {}).get(role) or {}
    if not over:
        return cfg
    paths = base_paths(cfg)
    paths.update({k: v for k, v in over.items() if k in PATH_KINDS})
    return {**cfg, "paths": paths}


def migrate_paths(cfg: dict, dry_run: bool = False) -> list[str]:
    """Carry state across when `paths:` changes. Returns what it did.

    Changing `paths.media` on the admin page pointed the camera wall at an
    empty directory and left 115 GB where it was -- green, with nothing to
    notice. That is the same class of loss `guard_state_paths()` exists to
    prevent, arriving from the direction it does not watch, so it is worth the
    machinery.

    Deliberately timid, because this is the most destructive thing in the
    package:

    * It moves only into a destination that is absent or empty. A non-empty one
      is two sets of state and this cannot know which is wanted.
    * It copies, verifies the file count, and only then swings the old
      directory aside to `<name>.moved-<stamp>`. Nothing is deleted, ever --
      that is a person's decision, made after they have seen it work.
    Local paths only. `paths:` is one set of directories for the whole stack,
    so on a split install the same change has to happen on each machine -- this
    carries the copy on the machine it runs on and says nothing about the
    others, which is better than pretending.

    * A file it cannot copy faithfully stops it. `/var/lib` to `/mnt/data` is a
      different filesystem, so ownership has to be recreated rather than
      inherited, and mosquitto's directory belongs to 1883 while postgres's
      belongs to 999. Half a move is worse than none.
    """
    marker = Path(os.environ.get("HOME_STACK_DEPLOY_ROOT")
                  or os.path.expanduser("~/.local/share/home-stack")) / PATHS_MARKER
    # `base_paths`, not the whole block: `by_host:` is a mapping of overrides,
    # and stringifying it would compare one dict against another as if it were
    # a directory that had moved.
    now = {k: str(v) for k, v in base_paths(cfg).items()}
    try:
        before = json.loads(marker.read_text())
    except (OSError, ValueError):
        before = {}

    # Everything that changed, checked before anything moves. A move that
    # discovers it needs root on the second of two paths has already done the
    # first, so the config, the marker and the disk disagree -- and the person
    # is told one command at a time, deploying between them to find out there
    # is another. One pass, one list, nothing touched until it can all be done.
    changed = []
    for kind, new in sorted(now.items()):
        old = before.get(kind)
        if old and old != new:
            changed.append((kind, Path(old), Path(new)))

    def by_hand_for(src: Path, dst: Path) -> str:
        # The parent first: a new path is usually somewhere that does not exist
        # yet -- that is what makes it new -- and rsync will not create a
        # missing parent. Without this the command handed to somebody who is
        # already dealing with a half-finished move fails on `mkdir ... No such
        # file or directory`.
        #
        # `<src>/ <dst>/`, and then `chown --reference`. The shorter
        # `<src> <dst-parent>/` form relies on the two leaf names being the
        # same: `paths.state` moved from `.../state` to `.../hs-state` would
        # copy into `.../state` instead, leaving the destination this deploy is
        # waiting for still empty. Trailing slashes name the destination
        # exactly; rsync then creates it owned by root under sudo, which the
        # chown puts back to whoever owns the source.
        return (f"sudo mkdir -p {shlex.quote(str(dst.parent))} && "
                f"sudo rsync -aH --numeric-ids {shlex.quote(str(src) + '/')} "
                f"{shlex.quote(str(dst) + '/')} && "
                f"sudo chown --reference={shlex.quote(str(src))} "
                f"{shlex.quote(str(dst))}")

    def nearest_existing(path: Path) -> Path:
        """The closest ancestor of *path* that is actually there.

        `os.access` on a directory that does not exist is False, so probing
        `dst.parent` refuses a perfectly ordinary move -- a second disk mounted
        at `/mnt/data` with nothing under it yet -- as "not writable", and then
        prints a sudo command that would fail too. What decides whether this
        account can create the tree is the deepest directory that exists.
        """
        here = path
        while not here.exists() and here != here.parent:
            here = here.parent
        return here

    blocked = []
    for kind, src, dst in changed:
        if not src.is_dir() or not any(src.iterdir()):
            continue
        if dst.exists() and any(dst.iterdir()):
            continue                      # already copied; checked properly below
        why = None
        anchor = dst if dst.exists() else nearest_existing(dst.parent)
        if not os.access(anchor, os.W_OK):
            why = f"{anchor} is not writable by this account"
        else:
            for root_, _dirs, files in os.walk(src, onerror=lambda e: None):
                bad = next((n for n in (_dirs + files)
                            if not os.access(os.path.join(root_, n), os.R_OK)), None)
                if bad:
                    why = f"{os.path.join(root_, bad)} is not readable by this account"
                    break
        if why:
            blocked.append((kind, src, dst, why))

    if blocked:
        lines = [f"{len(blocked)} of the paths that changed cannot be carried "
                 f"across by this account.", "Nothing has been moved."]
        for kind, src, dst, why in blocked:
            lines += ["", f"  paths.{kind}: {src} -> {dst}", f"    {why}"]
        lines += ["",
                  "A service's own files are the usual reason: the broker's "
                  "directory belongs to",
                  "uid 1883 and Postgres's to 999, and only root can read one "
                  "it does not own or",
                  "recreate that ownership on another filesystem.",
                  "", "Run these, then deploy again:", ""]
        lines += [f"  {by_hand_for(src, dst)}" for _k, src, dst, _w in blocked]
        raise DeployError("\n    ".join(lines) + "\n")

    if dry_run and changed:
        return [f"[dry-run] paths.{k}: would carry {s_} across to {d}"
                for k, s_, d in changed]

    done = []
    for kind, src, dst in changed:
        old, new = str(src), str(dst)
        if not src.is_dir() or not any(src.iterdir()):
            done.append(f"paths.{kind}: nothing at {old} to carry across")
            continue
        by_hand = by_hand_for(src, dst)
        # A destination that already holds a *complete* copy is the expected
        # state, not a conflict: the copy fails on a file this account cannot
        # read, prints the `sudo rsync` that finishes it, and says "then deploy
        # again". Refusing at that point would send somebody back to the
        # instruction they had just followed -- which this did.
        #
        # Complete means at least as many entries as the source. Fewer is a
        # half-finished copy and is refused with the rest.
        already = 0
        if dst.exists() and any(dst.iterdir()):
            # `rglob` walks as this account and silently skips a directory it
            # cannot read -- which on a real install is Postgres's, the one
            # entry whose absence would matter most. Counting both sides the
            # same blind way keeps the comparison honest: it is "as much as I
            # can see arrived as I can see", and what I cannot see is reported
            # rather than counted.
            already, blind_dst = _countable(dst)
            have, blind_src = _countable(src)
            if blind_src or blind_dst:
                out.sub(f"paths.{kind}: {len(blind_src or blind_dst)} "
                        f"directory(ies) could not be read to compare "
                        f"({', '.join((blind_src or blind_dst)[:2])})")
            if already < have:
                raise DeployError(
                    f"paths.{kind} changed from {old} to {new}, and both hold "
                    f"data.\n    {new} has {already} of the {have} entries in "
                    f"{old}, so it is neither\n    the old state nor a "
                    f"finished copy of it. Nothing was changed."
                    f"\n"
                    f"\n    Finish the copy, or empty {new}, then deploy "
                    f"again:"
                    f"\n"
                    f"\n      {by_hand}"
                    f"\n")
            out.step(f"paths.{kind}: {new} already holds all {have} "
                     f"entries from {old}")
        else:
            out.step(f"paths.{kind}: {old} -> {new}")
        # rsync will not create a missing parent, and a new path is usually
        # somewhere that does not exist yet -- that is what makes it new.
        # Guarded, because "somewhere new" is often somewhere this account does
        # not own: a second disk mounted for exactly this, whose top directory
        # belongs to root. That used to reach the operator as a PermissionError
        # traceback out of pathlib, naming the directory and nothing else.
        try:
            dst.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise DeployError(
                f"cannot create {new}: {exc.strerror}."
                f"\n    Nothing was changed. {dst.parent} belongs to another "
                f"account, so the\n    directory has to be made by one that "
                f"can write there -- and the copy has\n    to be made by one "
                f"that can read every file, which is the same command."
                f"\n"
                f"\n    Run this, then deploy again:"
                f"\n"
                f"\n      {by_hand}"
                f"\n") from exc
        # -aH --numeric-ids: ownership by number, because the uids that matter
        # here (1883, 999) may not exist as names on the target.
        rsync = ["rsync", "-aH", "--numeric-ids", f"{src}/", f"{dst}/"]
        # Not re-run over a copy somebody already finished under sudo: this
        # process cannot read those files, so it would fail on the first one
        # and undo nothing but its own progress.
        result = (subprocess.CompletedProcess(rsync, 0, "", "") if already
                  else subprocess.run(rsync, capture_output=True, text=True))
        if result.returncode != 0:
            detail = (result.stderr or "").strip().splitlines()
            raise DeployError(
                f"could not carry paths.{kind} across:\n    "
                + "\n    ".join(detail[:3])
                + "\n    Nothing was removed and nothing was changed."
                  "\n"
                  "\n    A service's own files are the usual reason: the "
                  "broker's directory belongs\n    to uid 1883 and Postgres's "
                  "to 999, and only root can read one it does not\n    own or "
                  "recreate that ownership on another filesystem."
                  "\n"
                  # The command, not a description of it. "run the same rsync
                  # under sudo" is advice somebody then has to reconstruct,
                  # from a line they cannot see, about paths they would have to
                  # retype -- at the moment they are already dealing with a
                  # half-finished move.
                  "\n    Run this, then deploy again:"
                  f"\n"
                  f"\n      {by_hand}"
                  f"\n")
        moved = sum(1 for _ in dst.rglob("*"))
        had = sum(1 for _ in src.rglob("*"))
        if moved < had:
            raise DeployError(
                f"paths.{kind}: copied {moved} of {had} entries. Nothing was "
                f"removed;\n    the old directory is still {old}.")
        aside = src.with_name(src.name + ".moved")
        try:
            if not aside.exists():
                src.rename(aside)
                done.append(f"paths.{kind}: {had} entries carried to {new}; "
                            f"the old directory is now {aside}")
            else:
                done.append(f"paths.{kind}: {had} entries carried to {new}; "
                            f"{old} left in place ({aside} already exists)")
        except OSError:
            done.append(f"paths.{kind}: {had} entries carried to {new}; "
                        f"{old} left in place, it needs root to rename")

    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps(now, indent=2, sort_keys=True) + "\n")
    return done


def guard_state_paths(state: list[dict], service_dir: str) -> None:
    """Refuse a state path that resolves inside the deploy directory.

    This has cost the stack four outages: the camera registry, the button and
    light storage, the dashboard's notification bridges, and the portal's
    databases were each wiped by a re-deploy because their live config sat in
    the workspace the deploy replaces. The failure is silent -- a fresh clone
    restores nothing, the container starts happily with empty state, and the
    deploy goes green.
    """
    for entry in state:
        path = Path(entry["path"])
        if not path.is_absolute():
            raise DeployError(
                f"state path {entry['path']} is relative; it must be an "
                f"absolute path outside the deploy directory"
            )
        try:
            path.relative_to(Path(service_dir))
        except ValueError:
            continue
        raise DeployError(
            f"state path {entry['path']} is inside the deploy directory "
            f"({service_dir}). A re-deploy would destroy it."
        )


def migrate_renamed_state(state: list[dict], target) -> None:
    """Move state left behind by a service that has been renamed.

    Renaming a service renames its state directory with it, and the deployer
    would otherwise create the new one empty and start the service against it.
    For `home-web` becoming `home-core` that means the portal comes up with no
    user store: a green deploy, and nobody in the house can sign in.

    Only ever a move, only when the old path exists and the new one does not,
    and it says so out loud -- so a second deploy does nothing, and one that
    does something is visible in the log rather than inferred later from
    missing data.
    """
    for entry in state:
        old = entry.get("renamed_from")
        if not old:
            continue
        new = entry["path"]
        moved = target.run(
            f"if [ -e {shlex.quote(old)} ] && [ ! -e {shlex.quote(new)} ]; then "
            f"mkdir -p {shlex.quote(str(Path(new).parent))} && "
            f"mv {shlex.quote(old)} {shlex.quote(new)} && echo moved; fi",
            check=False, capture=True)
        if (moved.stdout or "").strip() == "moved":
            out.ok(f"moved state {old} -> {new}")


def compose_volume_names(unit: dict, compose_files: list[str]) -> list[str]:
    """The named volumes a unit's compose files declare."""
    names = []
    for f in compose_files:
        path = unit_dir(unit) / f
        if not path.exists():
            continue
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        for name in (doc.get("volumes") or {}):
            if name not in names:
                names.append(name)
    return names


def migrate_compose_volumes(unit: dict, compose_files: list[str], legacy: str,
                            project: str, target) -> None:
    """Carry named volumes across a compose project rename.

    Compose prefixes a named volume with its project, so renaming the project
    hands the service a brand new empty volume and leaves the real one on disk
    under the old name. Nothing fails: the container starts, and the state is
    simply gone. That is how the camera registry -- `camera_registry_data`, one
    of the four wipes this deployer exists to prevent -- and the proxy's issued
    certificates would have been lost to a rename that had nothing to do with
    them.

    Only volumes this unit's own compose files declare, so a project two
    services once shared cannot pull the other's data across. Copy rather than
    move, and only into a volume that does not exist yet: a second run finds
    the destination present and does nothing.
    """
    for vol in compose_volume_names(unit, compose_files):
        old_vol, new_vol = f"{legacy}_{vol}", f"{project}_{vol}"
        moved = target.run(
            f"if docker volume inspect {shlex.quote(old_vol)} >/dev/null 2>&1 && "
            f"! docker volume inspect {shlex.quote(new_vol)} >/dev/null 2>&1; then "
            f"docker volume create {shlex.quote(new_vol)} >/dev/null && "
            f"docker run --rm -v {shlex.quote(old_vol)}:/from "
            f"-v {shlex.quote(new_vol)}:/to busybox "
            f"sh -c 'cp -a /from/. /to/ 2>/dev/null; true' >/dev/null && "
            f"echo migrated; fi",
            check=False, capture=True)
        if (moved.stdout or "").strip() == "migrated":
            out.ok(f"migrated volume {old_vol} -> {new_vol}")


# ---------------------------------------------------------------------------
# Plugins
# ---------------------------------------------------------------------------
# A household cannot run on this package without either forking it or pushing
# its own services back into the core -- and the core has to stay clean under
# `sanitize.py --check` to remain redistributable. A plugin is the third answer:
# a directory, outside this tree, holding a `plugin.yml` whose `services:` block
# uses the same schema as deploy/manifest.yml.
#
# The core never imports, executes or knows about any particular plugin.
# Discovery, merge, done -- and the merge happens in all_services(), which is
# the one place every downstream step already reads from.

# Bumped when the shape of plugin.yml changes in a way an older deployer would
# mis-read. Refusing is the point: half-merging a plugin the deployer does not
# understand is the "green deploy, nothing happened" failure this stack is
# written against.
#   1  services, tiles, impact, contributes
#   2  `mounts:` -- a page the portal carries under its own origin (below)
#   3  `contributes.<assistant>.mcp_servers:` -- an MCP server the assistants
#      dial, present only while the plugin service behind it is switched on
#   4  `contributes.nanobot.member_secrets:` -- a credential each person holds
#      for themselves (their own key to a service the house already runs),
#      filled in on that person's admin page; and a skill with only a `floor:`
#   5  `documents:` -- what kind of document a plugin service takes, so the
#      portal's mail intake hands it one (a bank statement to the finance
#      service) as the person it belongs to
PLUGIN_CONTRACT = 5

# A mount is one path segment, lower case: what a person sees in the address
# bar, and what both the portal and the proxies route as a prefix.
MOUNT_PATH_RE = re.compile(r"/[a-z0-9][a-z0-9-]{0,31}\Z")
# Top-level paths the portal or the proxies already answer. A mount on one would
# shadow a page of the stack's own, or be shadowed by it, depending on which
# registered first -- both of which read as the plugin being broken.
CORE_PREFIXES = frozenset("""
    _code _house account alfred api camaras chat credentials debug devices enroll
    family family-chat files geo grocery healthz improve login logout luces
    mailboxes menu ping profiles projects static stats studio tasks theme x
""".split())
# What the proxy routes as a bare string prefix (`/family{rest:path}`): those
# match `/family-photos` too, and a core route registered first wins, so a
# mount that merely starts with one of these would never be reached through it.
PROXY_PREFIX_ROUTES = frozenset("""
    _code account alfred camaras chat credentials devices family family-chat
    files grocery geo improve luces mailboxes menu profiles projects static stats
    studio tasks theme
""".split())
MOUNT_MAX_UPLOAD_MB = 2048


# A mount may name cookies its pages set for themselves and its server reads
# (a file browser's own login, say): only those are forwarded, only on that
# mount's paths. Both proxies otherwise drop every cookie, and these are never
# forwarded whatever a plugin asks: the proxy's and the portal's sign-ins.
MOUNT_COOKIE_RE = re.compile(r"[A-Za-z0-9_-]{1,32}\Z")
MOUNT_COOKIES_NEVER = {"hc_session", "session", "device_token"}


def _check_mounts(doc: dict, spec_file: Path) -> None:
    """A plugin's `mounts:`, refused rather than half-read when malformed."""
    mounts = doc.get("mounts")
    if mounts is None:
        return
    if doc.get("contract", 0) < 2:
        raise DeployError(f"{spec_file} declares `mounts:`, which needs `contract: 2`")
    services = list((doc.get("services") or {}).keys())
    if not isinstance(mounts, list):
        raise DeployError(f"{spec_file}: `mounts:` must be a list")
    for m in mounts:
        path = str((m or {}).get("path") or "")
        if not MOUNT_PATH_RE.fullmatch(path):
            raise DeployError(f"{spec_file}: mount path {path!r} must be one lower-case segment, like /garden")
        if path[1:] in CORE_PREFIXES:
            raise DeployError(f"{spec_file}: mount {path} is a path the stack itself answers")
        shadow = next((p for p in sorted(PROXY_PREFIX_ROUTES) if path[1:].startswith(p)), None)
        if shadow:
            raise DeployError(f"{spec_file}: mount {path} starts with /{shadow}, which the proxy "
                              f"routes as a prefix -- it would never reach the mount")
        service = m.get("service") or (services[0] if len(services) == 1 else None)
        if service not in services:
            raise DeployError(f"{spec_file}: mount {path} must name one of this plugin's services "
                              f"({', '.join(services) or 'none'}) as `service:`")
        for key in ("house_only", "writes", "wasm"):
            if key in m and not isinstance(m[key], bool):
                raise DeployError(f"{spec_file}: mount {path}: `{key}` is true or false")
        mb = m.get("max_upload_mb")
        if mb is not None and not (isinstance(mb, int) and 1 <= mb <= MOUNT_MAX_UPLOAD_MB):
            raise DeployError(f"{spec_file}: mount {path}: `max_upload_mb` is a whole number, 1-{MOUNT_MAX_UPLOAD_MB}")
        cookies = m.get("cookies")
        if cookies is not None:
            if not isinstance(cookies, list) or not all(
                    isinstance(c, str) and MOUNT_COOKIE_RE.fullmatch(c) for c in cookies):
                raise DeployError(f"{spec_file}: mount {path}: `cookies` is a list of cookie names")
            own = sorted(set(cookies) & MOUNT_COOKIES_NEVER)
            if own:
                raise DeployError(f"{spec_file}: mount {path}: {', '.join(own)} is the stack's own "
                                  f"sign-in cookie and is never forwarded")


# A document destination's name is what the model answers with and what the
# person reads in the chat line, so a word, held like an MCP server's.
DOCUMENT_PATH_RE = re.compile(r"/[A-Za-z0-9._~/-]{0,200}\Z")


def _check_documents(doc: dict, spec_file: Path) -> None:
    """A plugin's `documents:`, refused rather than half-read when malformed.

    Each entry is a destination the portal's mail intake may hand a document
    to: a name, the plugin service and path that take it, and in a few words
    what it takes -- the model reads those words to decide, so a missing one
    is a destination nothing would ever be sent to."""
    rows = doc.get("documents")
    if rows is None:
        return
    if doc.get("contract", 0) < 5:
        raise DeployError(f"{spec_file} declares `documents:`, which needs `contract: 5`")
    if not isinstance(rows, list):
        raise DeployError(f"{spec_file}: `documents:` must be a list")
    services = list((doc.get("services") or {}).keys())
    for row in rows:
        row = row or {}
        name = str(row.get("name") or "")
        if not MCP_SERVER_NAME_RE.fullmatch(name):
            raise DeployError(f"{spec_file}: document destination {name!r} must be lower case "
                              f"letters, digits, - and _")
        service = row.get("service") or (services[0] if len(services) == 1 else None)
        if service not in services:
            raise DeployError(f"{spec_file}: document destination {name} must name one of this "
                              f"plugin's services ({', '.join(services) or 'none'}) as `service:`")
        if not DOCUMENT_PATH_RE.fullmatch(str(row.get("path") or "")) or ".." in str(row.get("path")):
            raise DeployError(f"{spec_file}: document destination {name} needs a `path:` on its "
                              f"service, like /api/documents")
        takes = str(row.get("takes") or "").strip()
        if not takes or len(takes) > 200:
            raise DeployError(f"{spec_file}: document destination {name} needs `takes:`, a few "
                              f"words saying which documents it takes (at most 200 characters)")


def plugin_documents(cfg: dict, plugins: list | None = None) -> list[dict]:
    """Every document destination whose service is switched on, as the portal
    reads it: `{name, url, takes}`. One that is off is left out, not pointed at
    nothing: the model would choose it and the send would fail every time."""
    out, seen = [], {}
    for plugin in (plugins if plugins is not None else load_plugins(cfg)):
        doc = plugin.get("doc") or {}
        services = list((doc.get("services") or {}).keys())
        for row in doc.get("documents") or []:
            name = str(row["name"])
            if name in seen:
                raise DeployError(f"two plugins declare document destination {name!r}: "
                                  f"{seen[name]} and {plugin.get('name')}")
            seen[name] = plugin.get("name")
            upstream = plugin_service_url(cfg, row.get("service") or services[0])
            if upstream:
                out.append({"name": name, "url": upstream + str(row["path"]),
                            "takes": str(row["takes"]).strip()})
    return out


# An MCP server's name is the key nanobot files it under and the middle of every
# tool it offers (`mcp_<server>_<tool>`), so it is held to the same shape as a
# skill name.
MCP_SERVER_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}\Z")


# A member secret is stored as `<NAME>_USER_<n>` and handed to that person's
# assistant as `<NAME>`. The core's own per-member keys are held: a plugin that
# declared one would be handed somebody's assistant API secret or proxy token.
MEMBER_SECRET_NAME_RE = re.compile(r"[A-Z][A-Z0-9_]{1,47}\Z")
CORE_MEMBER_SECRETS = frozenset({
    "NANOBOT_API_SECRET", "HOMECORE_PROXY_TOKEN", "PAPERLESS_API_TOKEN"})


def _check_member_secrets(doc: dict, spec_file: Path) -> None:
    """A plugin's `contributes.nanobot.member_secrets:`, refused when malformed.

    Each person's own credential for a service the house already runs -- their
    key to a photo library, say, which that service issues per account and this
    stack cannot mint. Only the per-member assistants receive it: `nanobot-house`
    signs in as nobody and sits in the shared rooms, so a person's credential
    there is a person's library answering whoever is in the kitchen.
    """
    for target, block in ((doc.get("contributes") or {}).items()):
        rows = (block or {}).get("member_secrets")
        if rows is None:
            continue
        if doc.get("contract", 0) < 4:
            raise DeployError(
                f"{spec_file} contributes `member_secrets:`, which needs `contract: 4`")
        if target != "nanobot":
            raise DeployError(
                f"{spec_file}: `member_secrets:` go to the per-member assistants "
                f"(`nanobot`) only, not {target} -- one person's credential in a "
                f"shared assistant answers for whoever is talking to it")
        if not isinstance(rows, list):
            raise DeployError(f"{spec_file}: `member_secrets:` must be a list")
        for row in rows:
            name = str((row or {}).get("name") or "") if isinstance(row, dict) else ""
            if not MEMBER_SECRET_NAME_RE.fullmatch(name) or re.search(r"_USER_\d+\Z", name):
                raise DeployError(
                    f"{spec_file}: member secret name {name!r} must be UPPER_SNAKE "
                    f"without a member suffix -- the deployer adds `_USER_<n>`")
            if name in CORE_MEMBER_SECRETS:
                raise DeployError(
                    f"{spec_file}: {name} is a per-member key this package owns")


def plugin_member_secrets(plugins: list[dict]) -> list[dict]:
    """Every `member_secrets:` row the configured plugins declare, in order,
    each as `{"name", "label", "help", "plugin"}`. Two plugins declaring one
    name is an error: the second would read the first one's credential."""
    out: dict[str, dict] = {}
    for plugin in plugins:
        block = ((plugin["doc"].get("contributes") or {}).get("nanobot") or {})
        for row in (block.get("member_secrets") or []):
            name = str(row["name"])
            if name in out:
                raise DeployError(
                    f"two plugins declare the member secret {name}: "
                    f"{out[name]['plugin']} and {plugin['name']}")
            out[name] = {"name": name, "label": str(row.get("label") or name),
                         "help": str(row.get("help") or ""),
                         "plugin": plugin["name"]}
    return list(out.values())


def _check_mcp_servers(doc: dict, spec_file: Path) -> None:
    """A plugin's `contributes.<service>.mcp_servers:`, refused when malformed.

    Each entry names the plugin service that answers it, because that service's
    `enabled:` is what decides whether the entry reaches the assistant at all --
    nanobot dials every server it is given, and one pointed at a container
    nobody deployed is a failed connect on the path of every message.

    Only a URL. A `command:` would be a process started *inside the assistant's
    container*, which is the core's image and not something a plugin gets to
    run code in; a plugin serves MCP from its own container and says where.
    """
    services = list((doc.get("services") or {}).keys())
    for target, block in ((doc.get("contributes") or {}).items()):
        servers = (block or {}).get("mcp_servers")
        if servers is None:
            continue
        if doc.get("contract", 0) < 3:
            raise DeployError(
                f"{spec_file} contributes `mcp_servers:` to {target}, which needs `contract: 3`")
        if not isinstance(servers, dict):
            raise DeployError(f"{spec_file}: `mcp_servers:` under {target} must be a mapping")
        for name, entry in servers.items():
            if not MCP_SERVER_NAME_RE.fullmatch(str(name)):
                raise DeployError(
                    f"{spec_file}: MCP server name {name!r} must be lower case letters, "
                    f"digits, - and _ (it becomes part of every tool name)")
            entry = entry or {}
            service = entry.get("service") or (services[0] if len(services) == 1 else None)
            if service not in services:
                raise DeployError(
                    f"{spec_file}: MCP server {name} must name one of this plugin's services "
                    f"({', '.join(services) or 'none'}) as `service:`")
            config = entry.get("config")
            if not isinstance(config, dict):
                raise DeployError(f"{spec_file}: MCP server {name} has no `config:` mapping")
            if "command" in config or "args" in config:
                raise DeployError(
                    f"{spec_file}: MCP server {name} is a `command:`. That would run inside the "
                    f"assistant's container; serve it from the plugin's own and give its `url:`")
            if not re.match(r"https?://", str(config.get("url") or "")):
                raise DeployError(f"{spec_file}: MCP server {name} needs an http(s) `url:`")


def plugin_service_url(cfg: dict, name: str) -> str:
    """Where the portal reaches a plugin's service: its role's address and its
    port, or "" while it is off. An address from `hosts:` rather than a `dns:`
    name -- a plugin has no `dns:` entry, and the portal runs on host
    networking, so loopback on a one-box install -- and no default port: a
    guessed number is some other service's."""
    svc = (cfg.get("services") or {}).get(name) or {}
    if not svc.get("enabled") or not isinstance(svc.get("port"), int):
        return ""
    role = str(svc.get("host") or "hub")
    address = str(((cfg.get("hosts") or {}).get(role) or {}).get("address") or "").strip()
    return f"http://{address}:{svc['port']}" if address else ""


def plugin_mounts(cfg: dict, plugins: list | None = None) -> list[dict]:
    """Every mount of a shipped or plugin service that is switched on, as the
    portal reads it: `{path, upstream, house_only, writes, max_bytes, wasm}`. House only and
    writable unless the plugin says otherwise: a mount carries a member's own
    data more often than not, and the safe way to be wrong is closed."""
    out = []
    # The shipped services' own mounts first, held to the same rules: a page
    # this package serves through the portal is declared beside the service in
    # the manifest, exactly as a plugin declares one, rather than written into
    # the portal by name.
    shipped = []
    for name, spec in ((load_yaml(MANIFEST) or {}).get("services") or {}).items():
        if spec.get("mounts"):
            _check_mounts({"contract": 2, "services": {name: spec}, "mounts": spec["mounts"]},
                          MANIFEST)
            shipped.append({"doc": {"services": {name: spec}, "mounts": spec["mounts"]}})
    for plugin in shipped + list(plugins if plugins is not None else load_plugins(cfg)):
        doc = plugin.get("doc") or {}
        services = list((doc.get("services") or {}).keys())
        for m in doc.get("mounts") or []:
            service = m.get("service") or services[0]
            upstream = plugin_service_url(cfg, service)
            if not upstream:
                continue
            mb = m.get("max_upload_mb")
            out.append({"path": m["path"], "upstream": upstream,
                        "house_only": m.get("house_only", True) is not False,
                        "writes": m.get("writes", True) is not False,
                        "max_bytes": mb * 1024 * 1024 if mb else None,
                        "wasm": bool(m.get("wasm")),
                        "cookies": list(m.get("cookies") or [])})
    seen: dict[str, int] = {}
    for m in out:
        seen[m["path"]] = seen.get(m["path"], 0) + 1
    clash = sorted(p for p, n in seen.items() if n > 1)
    if clash:
        raise DeployError(f"two plugins mount {', '.join(clash)}")
    # The proxy matches mounts as string prefixes too: /garden would take
    # /gardens' requests.
    overlap = sorted(f"{a} and {b}" for a in seen for b in seen if a != b and b.startswith(a))
    if overlap:
        raise DeployError(f"plugin mounts {', '.join(overlap)} overlap: one starts with the other")
    return out


def plugin_dirs(cfg: dict) -> list[Path]:
    """Resolve `plugins:` to directories.

    An entry is absolute, or relative to `paths.plugins`. That root is outside
    the package on purpose: it is where the household's own services live, and
    keeping them out of this tree is what lets `sanitize.py --check` stay clean
    on the core while a real house runs on it.
    """
    entries = cfg.get("plugins") or []
    if isinstance(entries, str):
        entries = [entries]
    root = Path(os.path.expanduser(
        str((cfg.get("paths") or {}).get("plugins")
            or "/var/lib/home-stack/plugins")))
    return [Path(os.path.expanduser(str(e))) if os.path.isabs(os.path.expanduser(str(e)))
            else root / str(e)
            for e in entries]


def load_plugins(cfg: dict) -> list[dict]:
    """Every configured plugin, or an error naming the one that failed.

    Never a silent skip. A plugin that does not load is a household service
    that will not deploy, and finding that out from a missing tile a week later
    is exactly the failure mode the rest of this file exists to prevent.
    """
    plugins = []
    seen: dict[str, Path] = {}
    for directory in plugin_dirs(cfg):
        if not directory.is_dir():
            raise DeployError(
                f"plugin directory {directory} does not exist. Remove it from "
                f"`plugins:` in config/home-stack.yml, or clone it there."
            )
        # Inside the package tree it would be swept up by sanitize.py, shipped
        # by any clone of this repo, and destroyed by a checkout. The whole
        # point of a plugin is that it lives somewhere else.
        try:
            directory.resolve().relative_to(ROOT.resolve())
        except ValueError:
            pass
        else:
            raise DeployError(
                f"plugin {directory} is inside the package tree ({ROOT}). "
                f"Plugins live outside it -- that is what keeps household data "
                f"out of the core and the core redistributable."
            )

        spec_file = directory / "plugin.yml"
        if not spec_file.exists():
            raise DeployError(f"{directory} has no plugin.yml")
        try:
            doc = yaml.safe_load(spec_file.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise DeployError(f"{spec_file} is not valid YAML: {exc}") from exc
        if not isinstance(doc, dict):
            raise DeployError(f"{spec_file} must be a mapping")

        contract = doc.get("contract")
        if contract is None:
            raise DeployError(
                f"{spec_file} does not declare `contract:`. Write "
                f"`contract: {PLUGIN_CONTRACT}` if it was written against this "
                f"deployer."
            )
        if not isinstance(contract, int) or contract > PLUGIN_CONTRACT:
            raise DeployError(
                f"{spec_file} declares contract {contract}; this deployer "
                f"understands up to {PLUGIN_CONTRACT}. Upgrade the package "
                f"rather than deploying a plugin it cannot read."
            )
        _check_mounts(doc, spec_file)
        _check_mcp_servers(doc, spec_file)
        _check_member_secrets(doc, spec_file)
        _check_documents(doc, spec_file)

        name = str(doc.get("name") or directory.name)
        if name in seen:
            raise DeployError(
                f"two plugins are called {name!r}: {seen[name]} and {directory}"
            )
        seen[name] = directory

        # Every unit carries where it came from, so that `dir:` resolves
        # against the plugin rather than against this repository. Stamped here,
        # once, rather than threaded through every call site that needs it.
        for svc in (doc.get("services") or {}).values():
            for unit in (svc.get("units") or []):
                unit["_root"] = str(directory)

        plugins.append({"name": name, "root": directory, "doc": doc})
    return plugins


# Skills the package ships, by directory. A plugin may not claim one of these
# names: the agent files a remote skill under the name it asked for, and remote
# outranks builtin, so the claim would hand a household service the
# instructions -- and the executed `SKILL_PYTHON.md` -- of a skill this package
# owns. `remote_skills.py` refuses the same names at run time and its set is the
# complete one (it also holds the rows in `SERVICE_SKILL_ENV` that ship no
# directory); this half exists so the answer is a failed deploy rather than a
# warning in a refresher thread nobody is watching.
SHIPPED_SKILLS_DIR = ROOT / "services" / "nanobot" / "nanobot" / "skills"
# The household's own skills, which the assistant ships beside upstream's.
HOUSEHOLD_SKILLS_DIR = ROOT / "services" / "nanobot" / "nanobot" / "household" / "skills_data"

# A skill name becomes a directory name under the agent's cache. Anything that
# is not a single path component escapes it.
SKILL_NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]*\Z", re.I)


# Written into every staged plugin floor so nanobot can tell one from a skill
# this package actually ships. Both sides must agree on the name; nanobot reads
# it in `agent/remote_skills.py`.
PLUGIN_FLOOR_MARKER = ".plugin-floor"


def shipped_skill_names() -> set[str]:
    names: set[str] = set()
    for root in (SHIPPED_SKILLS_DIR, HOUSEHOLD_SKILLS_DIR):
        try:
            names |= {d.name for d in root.iterdir() if (d / "SKILL.md").is_file()}
        except OSError:
            pass
    return names


def plugin_contributions(manifest: dict, service: str, cfg: dict) -> dict:
    """What the configured plugins add to one *core* service.

    This is the only place a plugin reaches into a service it does not own, and
    it is deliberately narrow and named rather than general. A household's own
    service can answer `GET <api>/skill` and own its assistant instructions --
    that mechanism already exists -- but the agent has to be told the address
    to ask, and the agent is nanobot, which the core ships. Nothing else in this
    deployer lets one service contribute to another, and nothing else should.

    Returns `{"env": {...}, "skills": [(name, var, rewrite)], "allowed_env_keys":
    [...], "floors": [(name, Path)], "mcp_servers": {name: {"service", "config",
    "plugin"}}}`.
    """
    env: dict[str, str] = {}
    mcp_servers: dict[str, dict] = {}
    skills: list[tuple[str, str, str | None]] = []
    allowed: list[str] = []
    floors: list[tuple[str, Path]] = []
    claimed: dict[str, str] = {}

    for plugin in manifest.get("_plugins") or []:
        block = ((plugin["doc"].get("contributes") or {}).get(service) or {})
        if not block:
            continue
        for key, value in (block.get("env") or {}).items():
            if key in env:
                raise DeployError(
                    f"two plugins contribute {key} to {service}: "
                    f"{claimed[key]} and {plugin['name']}"
                )
            env[str(key)] = str(interpolate(value, cfg))
            claimed[str(key)] = plugin["name"]
        for row in (block.get("skills") or []):
            name, var = row.get("name"), row.get("env")
            # No `env:` is a skill with no service behind it -- instructions
            # for something the house runs elsewhere -- and then the floor is
            # the skill rather than its fallback, so it must have one.
            if not name or not (var or row.get("floor")):
                raise DeployError(
                    f"{plugin['name']} contributes a skill to {service} with no "
                    f"{'name' if not name else 'env or floor'}"
                )
            if not SKILL_NAME_RE.fullmatch(str(name)):
                raise DeployError(
                    f"{plugin['name']}: skill name {name!r} is not a name. It "
                    f"becomes a directory in the agent's skill cache, so it "
                    f"may not contain a path."
                )
            if str(name) in shipped_skill_names():
                raise DeployError(
                    f"{plugin['name']}: skill {name!r} is one this package "
                    f"ships. A plugin adds a skill; it does not replace one."
                )
            if var:
                skills.append((str(name), str(var), row.get("rewrite")))
            floor = row.get("floor")
            if floor:
                path = plugin["root"] / floor
                if not (path / "SKILL.md").is_file():
                    raise DeployError(
                        f"{plugin['name']}: skill floor {path} has no SKILL.md"
                    )
                floors.append((str(name), path))
        allowed += [str(k) for k in (block.get("allowed_env_keys") or [])]
        services = list((plugin["doc"].get("services") or {}).keys())
        if service == "nanobot":
            for row in (block.get("member_secrets") or []):
                # The skill reads it through exec, which passes only what
                # allowedEnvKeys names -- so declaring it is allowing it.
                if str(row["name"]) not in allowed:
                    allowed.append(str(row["name"]))
        for server, entry in ((block.get("mcp_servers") or {}).items()):
            if server in mcp_servers:
                raise DeployError(
                    f"two plugins contribute MCP server {server!r} to {service}: "
                    f"{mcp_servers[server]['plugin']} and {plugin['name']}")
            entry = entry or {}
            mcp_servers[str(server)] = {
                "service": entry.get("service") or (services[0] if len(services) == 1 else None),
                "config": entry.get("config") or {},
                "plugin": plugin["name"],
            }

    member_secrets = ([r["name"] for r in plugin_member_secrets(
        manifest.get("_plugins") or [])] if service == "nanobot" else [])
    return {"env": env, "skills": skills, "allowed_env_keys": allowed,
            "floors": floors, "mcp_servers": mcp_servers,
            "member_secrets": member_secrets}


def skill_services_value(skills: list) -> str:
    """The `NANOBOT_SKILL_SERVICES` string remote_skills.py parses."""
    parts = []
    for name, var, rewrite in skills:
        entry = f"{name}={var}"
        if rewrite:
            entry += f":{rewrite}"
        parts.append(entry)
    return ",".join(parts)


def unit_root(unit: dict) -> Path:
    """Where a unit's `dir:` is relative to -- its plugin, or this package."""
    return Path(unit.get("_root") or ROOT)


def deploy_identity() -> list:
    """`["-i", <key>]` for the key this stack manages, or nothing.

    The admin page generates and imports a deploy key into
    `{paths.config}/ssh`, and inside that container it is `~/.ssh` -- so ssh
    finds it by default and everything worked. From a shell on the host it is
    not a default identity, so the same deploy that succeeds from the page
    fails from the command line with "Permission denied (publickey)", which
    reads as a broken key rather than as one nobody offered.

    Empty when there is no such key: an install that uses the account's own
    ~/.ssh keeps doing exactly that.
    """
    global _CFG_CACHE
    try:
        if _CFG_CACHE is None:
            # `load_yaml`, not a `load_config` -- this module has never had one,
            # so the name raised NameError, the blanket `except` below swallowed
            # it, and every call fell back to the default path. On a household
            # that has moved `paths.config` that is silently the wrong place to
            # look, which is precisely the "Permission denied (publickey)" this
            # function exists to stop.
            #
            # Cached because this is called once per ssh, scp and rsync in a
            # deploy, and re-reading and re-parsing the config each time buys
            # nothing: the key does not move mid-run.
            _CFG_CACHE = load_yaml(CONFIG) if CONFIG.exists() else {}
        base = Path((base_paths(_CFG_CACHE) or {})
                    .get("config", "/var/lib/home-stack/config"))
    except Exception:  # noqa: BLE001 - no config yet is not a reason to fail
        base = Path("/var/lib/home-stack/config")
    for name in ("id_ed25519", "id_rsa"):
        key = base / "ssh" / name
        if key.is_file():
            return ["-i", str(key)]
    return []


_CFG_CACHE = None


def unit_dir(unit: dict) -> Path:
    return unit_root(unit) / unit["dir"]


# Unit key -> the module that renders it. One entry, and the indirection is the
# point: `generated_compose: members` in the manifest says *that* a unit's
# services are rendered, and the module says how.
GENERATORS = {"members": "compose_members", "admin": "compose_admin",
              "alfred-mcp": "compose_alfred_mcp"}


_EXAMPLE_CONFIG: dict | None = None


def example_config() -> dict:
    """The shipped example config, with defaults applied and derived values
    filled in -- what a check with no household of its own renders against."""
    global _EXAMPLE_CONFIG
    if _EXAMPLE_CONFIG is None:
        cfg = load_yaml(ROOT / "config" / "home-stack.example.yml")
        apply_service_renames(cfg)
        apply_config_defaults(cfg)
        # What it would be warned about is the example's, and reads like ours.
        out.muted = True
        try:
            _EXAMPLE_CONFIG = derive(cfg, {})
        finally:
            out.muted = False
    return _EXAMPLE_CONFIG


def generated_compose_text(unit: dict) -> str:
    """What a unit's generated compose overlay says for the example household
    with every per-person option on, without writing it anywhere. "" for a unit
    with none.

    Every option on, because the question it answers is "does anything read
    this key": the example household ticks nobody's Programmer box, and a
    bridge rendered for nobody reads nothing.
    """
    key = unit.get("generated_compose")
    if not key or key not in GENERATORS:
        return ""
    cfg = json.loads(json.dumps(example_config(), default=str))
    for member in cfg.get("members") or []:
        member.setdefault("programmer", True)
        member.setdefault("whatsapp", True)
    try:
        return _generator(GENERATORS[key]).render(cfg)
    except Exception:                                      # noqa: BLE001
        return ""


def ensure_generated_compose(unit: dict, cfg: dict) -> str | None:
    """Render this unit's generated compose overlay, and name it.

    A compose file that hardcodes one service per household member is a file
    that is wrong for every household but the one it was written for, and
    wrong quietly: compose asked to start a profile matching no service starts
    nothing and exits 0. The nanobot unit's per-member blocks are rendered from
    `services.nanobot.members` instead -- see deploy/compose_members.py.

    Imported here rather than at module scope: the renderer imports this module
    for `member_ids`, `share_folder` and the env-suffix rule, and those are the
    things it must not reimplement.
    """
    key = unit.get("generated_compose")
    if not key:
        return None
    if key not in GENERATORS:
        raise DeployError(f"unit {unit.get('name')}: no generator named {key!r}")
    return _generator(GENERATORS[key]).write(cfg, unit_dir(unit)).name


def _generator(name: str):
    """A renderer module beside this file, by path rather than by name.

    `import compose_members` needs this directory on sys.path, which it is when
    deploy.py is the script and is not when the admin page loads it from a
    file path. Same directory, either way.
    """
    import importlib.util
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).resolve().parent / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    # Registered before it is executed: the renderer looks through sys.modules
    # for the deployer, and this module is in there under whatever name loaded
    # it.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def plugin_services(manifest: dict) -> dict:
    """`{service name: spec}` contributed by plugins, in configured order.

    Two plugins claiming one service name is an error here rather than a
    last-one-wins overwrite. Whose service actually deployed would otherwise
    depend on the order of a list in the config file, and the one that lost
    would leave no trace at all.
    """
    services: dict[str, dict] = {}
    origin: dict[str, str] = {}
    for plugin in manifest.get("_plugins") or []:
        for name, spec in (plugin["doc"].get("services") or {}).items():
            if name in services:
                raise DeployError(
                    f"service {name!r} collides: declared by both "
                    f"{origin[name]} and {plugin['name']} "
                    f"({plugin['root']}). Rename it in one of them."
                )
            services[name] = spec
            origin[name] = plugin["name"]
    return services


def all_services(manifest: dict, cfg: dict) -> dict:
    """The deployable set: the core services, the optional ones whose feature
    is switched on, and whatever the configured plugins contribute.

    The optional ones used to be listed and undeployable -- `all` skipped them
    and naming one was an unknown-service error.

    This is the one place the set is assembled, which is why plugins merge
    here: ordering, `depends_on`, dispatch and `--check-contract` all read from
    it already, so a plugin service is indistinguishable from a core one
    everywhere downstream.
    """
    services = dict(manifest.get("services") or {})
    vps = (cfg.get("cloud", {}).get("vps") or {})
    if vps.get("enabled") and vps.get("managed", True):
        # Everything the VPS runs is the one proxy. Whether it also forwards the
        # entry page is a flag on that proxy, not a second service -- there is no
        # unit that puts application code or household data out there.
        #
        # `managed:` is a second question and not the same one. "There is a VPS"
        # and "this stack deploys it" are different facts, and collapsing them
        # into `enabled` left no way to describe the ordinary case of a machine
        # somebody set up by hand: the deployer needs a shell account there to
        # rsync a tree and run compose, and a VM provisioned with nothing but a
        # `-N` tunnel account has none. Enabled-and-failing trains a household
        # to ignore a red deploy, which is the same disease as a green one that
        # hides a wiped config -- so this says it instead.
        services.update(manifest.get("optional_services") or {})

    # `update()` would let a plugin silently take over a core service -- and a
    # shadowed `home-core` is a household's portal replaced by something a
    # deploy never mentioned. Collision is an error.
    for name, spec in plugin_services(manifest).items():
        if name in services:
            raise DeployError(
                f"plugin service {name!r} collides with a service this package "
                f"already ships. Rename it in its plugin.yml -- a plugin cannot "
                f"replace a core service."
            )
        services[name] = spec
    return services


# --------------------------------------------------------------------------
# The entry page on a web host
# --------------------------------------------------------------------------

# The file a publish adds, so the check afterwards can tell *this* upload from
# whatever the host was already serving. A page that answers 200 proves only
# that the host is up: the copy it served before the deploy answers 200 too,
# and a script that uploaded into the wrong folder looks exactly like success.
ENTRY_PAGE_STAMP = "version.txt"
# How long the host gets to serve it. Generous: shared hosting can take a while
# to notice a file that changed under its cache.
ENTRY_PAGE_VERIFY_TIMEOUT = 90

# Where the credentials live. Secrets, not config: the config file is the one
# the admin page shows in full. The script receives them as DEPLOY_USER and
# DEPLOY_PASSWORD, the names a Programmer project's deploy script gets, so one
# script can serve both places.
ENTRY_PAGE_USER_KEY = "ENTRY_PAGE_DEPLOY_USER"
ENTRY_PAGE_PASSWORD_KEY = "ENTRY_PAGE_DEPLOY_PASSWORD"


def entry_page_settings(cfg: dict) -> dict:
    """`cloud.entry_page`, with every key present. Off unless switched on."""
    return {"publish": False, "url": "", "deploy_script": "",
            **((cfg.get("cloud") or {}).get("entry_page") or {})}


def publish_entry_page(target: Target, unit: dict, cfg: dict, secrets: dict,
                       remote_dir: str) -> None:
    """Copy the entry page to the household's web host, if it has one.

    The page is part of the portal, so deploying the portal updates it -- it
    used to be a separate job that nobody ran, and the public copy was months
    older than the one at home. How it reaches the host is the household's own
    script (`cloud.entry_page.deploy_script`): hosts differ in protocol, port,
    folder layout and which files are theirs, and none of that belongs in this
    package. What the package owns is what is published and the proof it
    arrived.

    The script runs in a folder holding exactly what is published -- the
    unit's build context minus `publish.exclude` -- plus `version.txt`, which
    carries a value made for this run. Afterwards that file is fetched from
    `cloud.entry_page.url` and must carry the same value, or the deploy fails.

    Never published: the user store. It is state, so it is not in the build
    context, and a script that deletes what it did not upload would remove
    the host's own copy -- which is why the script, not this function, decides
    what it may delete.
    """
    conf = entry_page_settings(cfg)
    if not conf.get("publish"):
        return
    script = str(conf.get("deploy_script") or "").strip()
    url = str(conf.get("url") or "").strip().rstrip("/")
    missing = [what for what, value in (("deploy script", script), ("address", url))
               if not value]
    if missing:
        raise DeployError(
            f"cloud.entry_page.publish is on, but its {' and '.join(missing)} "
            f"{'is' if len(missing) == 1 else 'are'} empty. Fill "
            f"{'it' if len(missing) == 1 else 'them'} in on the admin page "
            f"(Site, Cloud), or turn publishing off.")
    if not url.startswith(("https://", "http://")):
        raise DeployError(f"cloud.entry_page.url must start with https:// "
                          f"(it is {url!r})")

    out.sub(f"publishing the entry page to {url}")
    stamp = os.urandom(8).hex()
    # A sibling of the unit's directory, not inside it: that one is pushed
    # with --delete, and is what the local container is built from.
    staging = f"{remote_dir}.publish"
    excludes = " ".join(f"--exclude={shlex.quote(p)}"
                        for p in (unit.get("publish") or {}).get("exclude", []))
    target.run(
        f"rm -rf {shlex.quote(staging)} && mkdir -p {shlex.quote(staging)} && "
        f"rsync -a {excludes} {shlex.quote(remote_dir + '/')} "
        f"{shlex.quote(staging + '/')} && "
        f"printf '%s\\n' {shlex.quote(stamp)} > "
        f"{shlex.quote(staging + '/' + ENTRY_PAGE_STAMP)}")

    # The script travels in the environment and never on a command line, for
    # the reason Target.run gives for secrets: it is the household's, and it
    # names their host. The credentials go the same way.
    env = {
        "HOME_STACK_PUBLISH_SCRIPT": script,
        "PUBLISH_URL": url,
        "DEPLOY_USER": secrets.get(ENTRY_PAGE_USER_KEY, ""),
        "DEPLOY_PASSWORD": secrets.get(ENTRY_PAGE_PASSWORD_KEY, ""),
    }
    result = target.run('bash -eo pipefail -c "$HOME_STACK_PUBLISH_SCRIPT"',
                        cwd=staging, env=env, check=False, timeout=1200)
    if result.returncode != 0:
        raise DeployError(f"the entry page's deploy script failed "
                          f"(exit {result.returncode}); its output is above")
    out.ok("deploy script done")

    # The query string is for the host's cache, not for the page: LiteSpeed and
    # friends happily serve the last version.txt they saw for minutes.
    verify(target, [
        {"http": f"{url}/{ENTRY_PAGE_STAMP}?v={stamp}", "expect": stamp,
         "timeout": ENTRY_PAGE_VERIFY_TIMEOUT,
         "fail_message": f"{url}/{ENTRY_PAGE_STAMP} does not carry this "
                         f"publish's value -- the script uploaded somewhere "
                         f"that address does not serve, or nothing at all"},
        {"http": f"{url}/", "expect_status": 200,
         "timeout": min(30, ENTRY_PAGE_VERIFY_TIMEOUT),
         "fail_message": f"the files arrived but {url}/ does not answer 200"},
    ], {}, {}, staging)
    target.run(f"rm -rf {shlex.quote(staging)}", check=False)


def unit_image_specs(unit: dict) -> list[tuple[str, str, str | None]]:
    """(tag, context, stage) for every image the unit's `image_build` names --
    one entry or a list, each a tag string or a dict. The one reading of that
    field, for the build and for the tags a red run has to put back, so the two
    cannot drift apart."""
    builds = unit.get("image_build")
    out = []
    for b in (builds if isinstance(builds, list) else ([builds] if builds else [])):
        if isinstance(b, dict):
            out.append((b["tag"], b.get("context", "."), b.get("target")))
        else:
            out.append((str(b), ".", None))
    return out


def unit_image_tags(unit: dict) -> list[str]:
    """Every tag `build_unit_images` writes for this unit."""
    return [tag for tag, _ctx, _stage in unit_image_specs(unit)]


# What a tag pointed at could not be read (the daemon or ssh failed). Kept
# apart from "unset", which a restore answers by removing the tag: a transient
# error must never turn into deleting a tag that existed.
UNKNOWN_IMAGE = "?"


def failed_test_output(text: str) -> str:
    """What a red suite is reported with: its failing lines, then its end. The
    end alone is often a page of checks that passed after the one that did not."""
    failing = [line[:400] for line in text.splitlines()
               if re.search(r"\bFAIL(ED)?\b|^E  |AssertionError|Traceback", line)][:20]
    return "\n".join(failing + ["...", text[-800:]])


def image_ids(target, tags: list[str], remote_dir: str) -> dict[str, str | None]:
    """What each tag points at right now: an image id, None if it is unset, or
    UNKNOWN_IMAGE if docker could not say."""
    if not tags:
        return {}
    ids: dict[str, str | None] = {}
    for tag in tags:
        r = target.run(f"docker image inspect -f '{{{{.Id}}}}' {shlex.quote(tag)}",
                       cwd=remote_dir, check=False, capture=True)
        if r.returncode == 0 and (r.stdout or "").strip():
            ids[tag] = (r.stdout or "").strip().splitlines()[0]
        elif "no such image" in ((r.stderr or "") + (r.stdout or "")).lower():
            ids[tag] = None
        else:
            ids[tag] = UNKNOWN_IMAGE
    return ids


def restore_image_tags(target, before: dict[str, str | None], remote_dir: str, out) -> None:
    """Point every tag back where it was before a build whose tests failed.

    The build retags first and the gate runs after (see deploy_service), so
    without this a red run left the shared tag -- `alfred-nanobot:latest`, the
    image five assistants run -- on the code the gate had just rejected. The
    running containers hold the old image by id, so nothing changed at once;
    but the next `compose up` without a rebuild (a sibling unit's deploy, `gpu
    off`, a manual up) recreated them on it, and the old image, now untagged,
    could be pruned, taking the rollback with it. A tag that did not exist
    before is removed, so nothing can start on the rejected build by name."""
    for tag, old in before.items():
        if old == UNKNOWN_IMAGE:
            out.warn(f"{tag} was not readable before the build, so it is left as it is; "
                     f"check it with `docker image ls` before the next `up`")
            continue
        if old:
            r = target.run(f"docker tag {shlex.quote(old)} {shlex.quote(tag)}",
                           cwd=remote_dir, check=False, capture=True)
        else:
            r = target.run(f"docker image rm {shlex.quote(tag)}",
                           cwd=remote_dir, check=False, capture=True)
        if r.returncode == 0:
            out.sub(f"{tag} put back to {'the previous image' if old else 'unset'}")
        elif not old and "no such image" in ((r.stderr or "") + (r.stdout or "")).lower():
            # Unset before and still unset: a registry image `compose config
            # --images` listed that nothing pulled. Nothing to put back.
            continue
        else:
            out.warn(f"could not put {tag} back: {((r.stderr or r.stdout) or '').strip()[:200]}")


def _image_build_options(unit: dict, tag: str) -> dict:
    """The `image_build` entry for *tag*, when it is a dict: `dockerfile`,
    `source`. Kept beside `unit_image_specs` rather than widening its
    tuple, which the tag-restore path also reads."""
    builds = unit.get("image_build")
    for b in (builds if isinstance(builds, list) else ([builds] if builds else [])):
        if isinstance(b, dict) and b.get("tag") == tag:
            return b
    return {}


def stage_skill_floors(tree: Path, skills_dir: str, floors: list) -> int:
    """Copy each plugin's floor skill into *tree*/*skills_dir*, marked.

    A floor is staged into the *builtin* skills directory on purpose --
    SkillsLoader reads workspace, then remote, then builtin, so this is the
    only tier where the live copy the service serves still wins. But nanobot
    also derives "skills this package ships" from that same directory, and it
    does so at runtime, after this staging. So an unmarked floor made the
    remote entry look like a name collision and it was dropped -- leaving the
    floor as the only copy, the exact opposite of what a floor is for.

    The two collision checks that matter both run before the marker:
    `plugin_contributions` refuses a plugin skill named after a shipped one,
    and the `exists()` check here refuses a floor that would overwrite one.
    """
    for skill_name, floor in floors:
        dest = tree / skills_dir / skill_name
        if dest.exists():
            raise DeployError(
                f"a plugin's floor skill {skill_name!r} would "
                f"overwrite one this package ships"
            )
        shutil.copytree(floor, dest)
        (dest / PLUGIN_FLOOR_MARKER).write_text(
            "Written by deploy/deploy.py. This directory is a "
            "plugin's floor copy, not a skill this package ships; "
            "the live one is served by the plugin's own service.\n",
            encoding="utf-8")
    return len(floors)


def rename_assistant_in(tree: Path, patterns: list, cfg: dict) -> int:
    """The assistant's own name in the files *patterns* match under *tree*."""
    renamed = 0
    for pattern in patterns or []:
        for path in sorted(tree.glob(pattern)):
            if not path.is_file():
                continue
            original = path.read_text(encoding="utf-8")
            updated = apply_assistant_name(original, cfg)
            if updated != original:
                path.write_text(updated, encoding="utf-8")
                renamed += 1
    return renamed


def push_image_sources(unit: dict, cfg: dict, contributions: dict, target,
                       remote_dir: str, out) -> None:
    """Ship the tree of every `image_build` entry that names a `source:`.

    The unit's own directory is what reaches `remote_dir`; an image built from
    another tree (`context: ../<tree>`) would find nothing at its context there. Its tree goes to that context, staged the way
    the unit's own is where it reaches the image: the plugins' floor skills
    (`skill_floors:`) and the assistant's name (`assistant_name_in:`), both
    relative to the source tree. Config the containers mount stays the unit's.
    """
    builds = unit.get("image_build")
    for b in (builds if isinstance(builds, list) else ([builds] if builds else [])):
        if not isinstance(b, dict) or not b.get("source"):
            continue
        src = ROOT / b["source"]
        if not src.is_dir():
            raise DeployError(f"image {b.get('tag')}: source {b['source']} does not exist")
        dest_dir = os.path.normpath(os.path.join(remote_dir, b["context"]))
        staging = Path(tempfile.mkdtemp(prefix="home-stack-"))
        try:
            tree = staging / "src"
            shutil.copytree(src, tree, symlinks=True,
                            ignore=shutil.ignore_patterns(
                                ".git", "__pycache__", "node_modules", ".venv"))
            floors = (contributions.get("floors") or []) if b.get("skill_floors") else []
            staged = stage_skill_floors(tree, b.get("skill_floors") or "", floors)
            renamed = rename_assistant_in(tree, b.get("assistant_name_in") or [], cfg)
            target.push(tree, dest_dir)
            out.ok(f"image {b.get('tag')}: {b['source']} staged ({staged} plugin "
                   f"skill floor(s), assistant named in {renamed} file(s))")
        finally:
            shutil.rmtree(staging, ignore_errors=True)


def build_unit_images(unit: dict, target, remote_dir: str, env: dict, out,
                      cfg: dict | None = None) -> None:
    # One image, built by name, before compose runs. Not the same thing as
    # `build: true`: that maps to `docker compose build`, which builds what
    # a *service* declares. These compose files deliberately declare no
    # per-service `build:` — five services sharing one image would have
    # Compose build the same Dockerfile five times and export five
    # byte-identical copies — so nothing built it at all and `up` fell
    # through to `docker pull alfred-nanobot`, which is not a registry
    # image and never will be. A shell script used to do this; deleting it
    # took the build with it.
    # A list, when a unit builds more than one image out of one context --
    # a runtime image and the test stage beside it. One entry stays one
    # entry; nothing that declared a single image has to change.
    for tag, context, stage in unit_image_specs(unit):
        options = _image_build_options(unit, tag)
        # A named stage, for a Dockerfile that keeps its test tooling out
        # of the runtime image. Without it the only way to run a service's
        # own suite against the thing being deployed is to ship pytest to
        # the house.
        staged = f"--target {shlex.quote(stage)} " if stage else ""
        dockerfile = (f"-f {shlex.quote(context.rstrip('/') + '/' + options['dockerfile'])} "
                      if options.get("dockerfile") else "")
        target.run(
            f"docker build {staged}{dockerfile}-t {shlex.quote(tag)} {shlex.quote(context)}",
            cwd=remote_dir, env=env)
        out.ok(f"image {tag} built")


def deploy_service(name: str, spec: dict, cfg: dict, secrets: dict,
                   targets: dict[str, Target], only: str | None,
                   remote_root: str, plugins: list | None = None) -> None:
    out.step(f"{name} - {spec.get('description', '')}")

    # Only a core service can be contributed to; a plugin extending another
    # plugin would be a dependency between two things this package does not
    # ship, and neither of them needs the core to broker it.
    contributions = plugin_contributions({"_plugins": plugins}, name, cfg)

    svc_cfg = (cfg.get("services") or {}).get(name) or {}
    # The admin page is the only way to turn a disabled service back on, so it
    # is the one service `enabled: false` does not apply to -- from the page
    # itself or from a hand-edited config.
    if name != "admin" and not svc_cfg.get("enabled", True):
        out.sub("disabled in config, skipping")
        return

    role = spec.get("role") or svc_cfg.get("host")
    target = targets.get(role)
    if target is None:
        raise DeployError(f"no host configured for role '{role}'")
    out.sub(f"target: {target}")
    if name in ("nanobot", "nanobot-house"):
        # One assistant image for everyone since the switch; the per-member
        # key that chose between two is read nowhere now.
        stale = _generator("compose_members").legacy_image_keys(cfg)
        if stale:
            out.warn(f"{', '.join(stale)}: no longer used (every assistant runs "
                     f"alfred-nanobot:latest); remove it from the site config")

    # From here on, `{paths.*}` means what it means *on that machine*. A role
    # with no override sees the same dict it always did.
    scoped = paths_for_role(cfg, role)
    if scoped is not cfg:
        changed = {k: v for k, v in base_paths(scoped).items()
                   if v != base_paths(cfg).get(k)}
        cfg = scoped
        out.sub(f"{role} has its own paths: "
                + ", ".join(f"{k}={v}" for k, v in sorted(changed.items())))

    for unit in spec.get("units", []):
        unit_name = unit["name"]
        if only and unit_name != only:
            continue
        out.sub(f"-- unit: {unit_name}")

        # Per unit, not per service: two units of one service can read different
        # variables, and the proxy has no business receiving the portal's keys.
        env = collect_env(spec, unit, secrets, cfg, contributions)
        out.sub(f"{len(env)} settings supplied")

        local_dir = unit_dir(unit)
        if not local_dir.exists():
            raise DeployError(f"{unit['dir']} does not exist")
        remote_dir = f"{remote_root}/{name}/{unit_name}"

        # Interpolated first: the guard has to see the path the mount will
        # actually use, not the template it came from.
        state = interpolate(unit.get("state", []), cfg)
        guard_state_paths(state, remote_dir)
        migrate_renamed_state(state, target)

        # State directories are created before the compose run, so a bind mount
        # can never be the thing that creates them -- docker would make an empty
        # root-owned directory and the service would start with no state at all,
        # which is exactly how a green deploy hides a wiped config.
        for entry in state:
            if entry.get("kind") == "file":
                # A bind-mounted path that does not exist is created by docker
                # as a *directory*, and the container then fails to read what it
                # expects to be a file -- with an error that names neither.
                parent = str(Path(entry["path"]).parent)
                target.run(f"mkdir -p {shlex.quote(parent)}")
                probe = target.run(f"test -e {shlex.quote(entry['path'])}",
                                   check=False, capture=True)
                if probe.returncode != 0 or target.dry_run:
                    src = entry.get("seed_from_local")
                    if src and (ROOT / src).exists():
                        # Seed from what is on this machine -- the admin page's
                        # config and credentials start as copies of the ones the
                        # installer produced, then diverge as it edits them.
                        target.push_file(ROOT / src, entry["path"])
                        out.ok(f"seeded {Path(entry['path']).name} from {src}")
                    else:
                        target.run(
                            f"printf '%s' {shlex.quote(entry.get('seed', ''))} "
                            f"> {shlex.quote(entry['path'])}"
                        )
                continue

            target.run(f"mkdir -p {shlex.quote(entry['path'])}")
            # `mode:` where a service refuses a directory that is too open.
            # ssh is the one that does: it ignores a key whose directory is
            # group-readable and says so only in a log nobody is reading. Set
            # every time rather than only at creation -- a directory made by an
            # older deploy is exactly the one that has the wrong mode.
            if entry.get("mode"):
                target.run(f"chmod {shlex.quote(str(entry['mode']))} "
                           f"{shlex.quote(entry['path'])}")

            if entry.get("require_file"):
                required = f"{entry['path']}/{entry['require_file']}"
                probe = target.run(f"test -f {shlex.quote(required)}",
                                   check=False, capture=True)
                if probe.returncode != 0 and not target.dry_run:
                    seed = entry.get("seed_from")
                    seed_src = local_dir / seed if seed else None
                    if seed_src and seed_src.exists():
                        # Seed it rather than only complaining. The broker will
                        # not start against an empty config directory, and the
                        # example beside it is a working default -- refusing to
                        # copy a file we ship, and then failing on its absence,
                        # is a deploy that fails for no reason.
                        #
                        # The parent first: `require_file` may name a path a
                        # directory deep (`searxng/settings.yml`), and
                        # `push_file` is scp/copy2 -- neither creates one. The
                        # local branch raised a bare FileNotFoundError, which
                        # is not a DeployError and reached the operator as a
                        # traceback naming a file rather than the directory.
                        parent = str(Path(required).parent)
                        if parent and parent != entry["path"]:
                            target.run(f"mkdir -p {shlex.quote(parent)}")
                        target.push_file(seed_src, required)
                        out.ok(f"seeded {entry['require_file']} from {seed}")
                    else:
                        raise DeployError(
                            f"{required} does not exist on {target}." +
                            (f"\n    Copy {unit['dir']}/{seed} there and put "
                             f"real values in it." if seed else "")
                        )
            # `config_snapshots: <n>` -- pre-deploy copies of the *.json a unit
            # keeps beside its live config. Spelled `backup:` before
            # deploy/backup.py claimed that key for its per-entry policy
            # (`skip`/`bulk`/`postgres`); an int under the old name is still
            # honoured so a plugin written against it keeps working, but a
            # string belongs to the backup policy and is not a snapshot count.
            keep = entry.get("config_snapshots")
            if keep is None and isinstance(entry.get("backup"), int):
                keep = entry["backup"]
            if keep:
                backup_dir = f"{entry['path']}-backups"
                target.run(
                    f"mkdir -p {shlex.quote(backup_dir)} && "
                    f"if ls {shlex.quote(entry['path'])}/*.json >/dev/null 2>&1; then "
                    f"  stamp=$(date +%Y%m%d-%H%M%S); "
                    f"  mkdir -p {shlex.quote(backup_dir)}/$stamp && "
                    f"  cp -f {shlex.quote(entry['path'])}/*.json {shlex.quote(backup_dir)}/$stamp/; "
                    f"fi && "
                    f"ls -1t {shlex.quote(backup_dir)} 2>/dev/null | tail -n +{keep + 1} | "
                    f"while read -r old; do rm -rf {shlex.quote(backup_dir)}/$old; done",
                    check=False,
                )
                out.ok(f"live config snapshotted ({keep} kept)")

        if unit.get("member_profiles"):
            profile_dir = interpolate(unit["member_profiles"], cfg)
            target.run(f"mkdir -p {shlex.quote(profile_dir)}")
            count = 0
            for member in (cfg.get("members") or []):
                tmp = Path(tempfile.mkstemp(suffix=".md")[1])
                tmp.write_text(build_member_profile(cfg, member))
                try:
                    target.push_file(tmp, f"{profile_dir}/{member['id']}.md")
                finally:
                    tmp.unlink(missing_ok=True)
                count += 1
            out.ok(f"{count} member profile(s) generated")

        # The vhost block for the VPS's own Caddy, with the household's own
        # domain in it. Written beside the service so it is on the machine that
        # needs it; installing it is left to a person, because /etc/caddy
        # belongs to the machine rather than to this stack.
        if unit.get("vps_caddyfile"):
            # The tree is pushed further down, so on a machine this stack has
            # never deployed to there is nowhere to put this yet -- scp said
            # `dest open ...: No such file or directory` and the deploy stopped
            # before it had done anything. Invisible on any host with a
            # previous deploy behind it, which is every host anybody tested on.
            target.run(f"mkdir -p {shlex.quote(remote_dir)}")
            tmp = Path(tempfile.mkstemp(suffix=".caddy")[1])
            tmp.write_text(build_vps_caddyfile(cfg), encoding="utf-8")
            try:
                target.push_file(tmp, f"{remote_dir}/{unit['vps_caddyfile']}")
            finally:
                tmp.unlink(missing_ok=True)
            domain = ((cfg.get("cloud") or {}).get("vps") or {}).get("domain")
            if domain:
                out.ok(f"vhost for {domain} written to "
                       f"{unit['vps_caddyfile']} - append it to "
                       f"/etc/caddy/Caddyfile and reload")
            else:
                out.warn("cloud.vps.domain is empty, so the proxy serves no "
                         "name of its own and gets no certificate")

        # The dashboard's tiles. Written before the container starts, because
        # the compose file bind-mounts this path as a *file*: if it does not
        # exist when the mount is made, the daemon creates a directory there
        # and the portal opens a directory where it expects JSON. Mounting it
        # read-only is deliberate -- the deployer owns this file, and a portal
        # that could edit it would be editing something the next deploy
        # overwrites.
        # What the code broker checks a commit against (build_leak_guard), in a
        # directory of its own mounted read-only: a directory, so rewriting the
        # file each deploy is seen by a running container, where a single-file
        # mount would keep the inode it started with.
        if unit.get("leak_guard"):
            gdir = interpolate(unit["leak_guard"], cfg)
            target.run(f"mkdir -p {shlex.quote(gdir)} && chmod 700 {shlex.quote(gdir)}")
            rendered = build_leak_guard(cfg)
            tmp = Path(tempfile.mkstemp(suffix=".json")[1])
            tmp.write_text(rendered, encoding="utf-8")
            try:
                target.push_file(tmp, f"{gdir}/hashes.json")
                target.run(f"chmod 600 {shlex.quote(gdir)}/hashes.json")
            finally:
                tmp.unlink(missing_ok=True)
            out.ok(f"{len(json.loads(rendered)['items'])} value(s) a commit may not "
                   f"carry, hashed for the code broker")

        # The models the settings page switches while the assistants run. Here
        # too, so a config edited by hand and deployed is not undone by what
        # the page last wrote.
        if unit.get("live_models"):
            ldir = interpolate(unit["live_models"], cfg)
            target.run(f"mkdir -p {shlex.quote(ldir)}")
            tmp = Path(tempfile.mkstemp(suffix=".json")[1])
            tmp.write_text(json.dumps(live_models(cfg)), encoding="utf-8")
            tmp.chmod(0o644)
            try:
                target.push_file(tmp, f"{ldir}/{LIVE_MODELS_FILE}")
                target.run(f"chmod 644 {shlex.quote(ldir)}/{LIVE_MODELS_FILE}")
            finally:
                tmp.unlink(missing_ok=True)

        if unit.get("family_directory"):
            dest = interpolate(unit["family_directory"], cfg)
            target.run(f"mkdir -p {shlex.quote(str(Path(dest).parent))}")
            target.run(f"test -d {shlex.quote(dest)} && "
                       f"rmdir {shlex.quote(dest)} || true", check=False)
            rendered = build_family_directory(cfg)
            tmp = Path(tempfile.mkstemp(suffix=".json")[1])
            tmp.write_text(rendered, encoding="utf-8")
            try:
                target.push_file(tmp, dest)
            finally:
                tmp.unlink(missing_ok=True)
            out.ok(f"{len(json.loads(rendered)['people'])} member(s) written to "
                   f"the family directory")

        if unit.get("vision_gate"):
            write_vision_gate(target, cfg, target.run(
                'echo "${XDG_CONFIG_HOME:-$HOME/.config}"', capture=True).stdout.strip(), secrets, out)

        if unit.get("everyday_local"):
            write_everyday_local(target, cfg, target.run(
                'echo "${XDG_CONFIG_HOME:-$HOME/.config}"', capture=True).stdout.strip(), secrets, out)

        # `opencode_servers()` is the same question HomeCore is answered with,
        # so the two cannot disagree: empty here is exactly when OPENCODE_SERVERS
        # is empty there and every Programmer falls back to the assistant.
        # Writing anyway -- `cloud.opencode` off, or nobody ticked -- would put
        # every provider credential this household has onto the host and start
        # an `opencode serve` per ticked member, an agent with a shell behind
        # nothing but loopback, to back a feature nothing is routed to.
        if unit.get("opencode_config") and not opencode_servers(cfg):
            out.sub("cloud.opencode serves nobody, so no opencode is "
                    "configured and every Programmer runs on the assistant")
        elif unit.get("opencode_config"):
            # One opencode per member: its own config directory, its own agent,
            # its own MCP token, its own port, its own systemd instance.
            #
            # One server for the household is not an option, and not for
            # scale: opencode holds a single MCP block, so a shared server
            # would authenticate every member's tools as one person. The
            # profession spaces are open to everybody, so that is a second
            # member getting the first one's projects and share with nothing
            # failing.
            #
            # The restart is not tidiness either. opencode reads all of this
            # **at startup and never again** -- measured: an agent file added
            # to a running server does not appear in /agent, and an edited
            # prompt still serves the old text.
            root = interpolate(unit["opencode_config"], cfg)
            chosen = opencode_model(cfg)
            base = opencode_port_base(cfg)
            gen = _generator(GENERATORS["alfred-mcp"])
            agents = sorted((ROOT / "deploy/host/opencode/agents").glob("*.md"))

            cfgroot = target.run(
                'echo "${XDG_CONFIG_HOME:-$HOME/.config}"',
                capture=True).stdout.strip()
            target.run(f"mkdir -p {shlex.quote(cfgroot)}/home-stack")

            # The provider credentials, shared by every member's server: they
            # are the household's, not one person's. opencode reads them from
            # the environment and works the providers out on its own, which is
            # why no `provider` block is written and its config carries no
            # secrets.
            #
            # Only keys that are set. An exported empty one makes opencode
            # offer a provider that answers 401 on the first turn, which reads
            # as the model being broken rather than the credential being absent.
            lines = ["# Written by ./home-stack deploy. Provider credentials "
                     "for opencode.",
                     "# opencode discovers providers from these on its own; "
                     "its config carries no keys."]
            for key in OPENCODE_PROVIDER_KEYS:
                value = (secrets.get(key) or "").strip()
                if value:
                    lines.append(f"{key}={value}")
            # The Programmer's local model asks for a key too; the `home`
            # provider block names this variable rather than the value.
            if opencode_fallback(cfg) and (secrets.get("PROXY_SHARED_SECRET") or "").strip():
                lines.append(f"{OPENCODE_FALLBACK_KEY_ENV}="
                             f"{derive_programmer_local_key(secrets['PROXY_SHARED_SECRET'].strip())}")
            tmp = Path(tempfile.mkstemp(suffix=".env")[1])
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            try:
                dest_env = f"{cfgroot}/home-stack/opencode-providers.env"
                target.push_file(tmp, dest_env)
                target.run(f"chmod 600 {shlex.quote(dest_env)}")
            finally:
                tmp.unlink(missing_ok=True)
            out.ok(f"{len(lines) - 2} provider credential(s) given to opencode")

            # The checkout root, for the one host unit that needs it and is not
            # per member: opencode-preview-reaper.timer, which stops preview
            # servers a failed turn left running. Written here because this is
            # where the value is known -- the installer that enables the timer
            # has no config to read it from.
            ws_root = (base_paths(cfg) or {}).get("state", "")
            if ws_root:
                tmp = Path(tempfile.mkstemp(suffix=".env")[1])
                tmp.write_text(
                    "# Written by ./home-stack deploy. The directory the code\n"
                    "# broker checks projects out into; the reaper looks at\n"
                    "# nothing outside it.\n"
                    f"OPENCODE_WORKSPACE_ROOT={ws_root.rstrip('/')}"
                    "/nanobot-code-workspace\n", encoding="utf-8")
                try:
                    dest_ws = f"{cfgroot}/home-stack/opencode-workspace.env"
                    target.push_file(tmp, dest_ws)
                finally:
                    tmp.unlink(missing_ok=True)

            fallback = opencode_fallback(cfg)
            write_programmer_local(target, cfg, cfgroot, fallback, secrets, out)

            started, failed, unchanged, stopped = [], [], [], []
            serve_needed = opencode_serve_needed(cfg)
            server_password = (derive_opencode_password(secrets["PROXY_SHARED_SECRET"])
                               if secrets.get("PROXY_SHARED_SECRET") else "")
            members_here = list(gen.members(cfg))
            mismatch = (_opencode_version_mismatch(target, members_here[0], cfg)
                        if members_here else "")
            for index, member in enumerate(members_here):
                mroot = f"{root}/{member}"
                target.run(f"mkdir -p {shlex.quote(mroot)}/agents")
                # Everything this member's server reads at startup, hashed, so a
                # deploy that changes none of it does not restart the server.
                #
                # The restart is not free and it is not invisible: opencode holds
                # the Programmer's turn, so restarting it kills whatever that
                # person is in the middle of -- the event stream dies, the answer
                # never arrives, and the chat is left showing a question with no
                # reply. That happened here, four times in one afternoon, to
                # deploys that wrote byte-identical configuration.
                digest = hashlib.sha256()

                rendered = build_opencode_config(
                    member=member,
                    token=env.get(
                        f"ALFRED_MCP_TOKEN_{member_env_suffix(member)}", ""),
                    port=gen.port_for(cfg, member),
                    # Where this member's checkouts live, as the host sees them
                    # -- which is where opencode runs. Empty if the config has
                    # no `paths:` at all, and then no permission is granted
                    # rather than one naming the wrong directory.
                    workspace=(
                        f"{(base_paths(cfg) or {}).get('state', '').rstrip('/')}"
                        "/nanobot-code-workspace"
                        if (base_paths(cfg) or {}).get("state") else ""),
                    improve=(
                        f"{(base_paths(cfg) or {}).get('state', '').rstrip('/')}/improve"
                        if (base_paths(cfg) or {}).get("state") else ""),
                    fallback=fallback)
                digest.update(rendered.encode("utf-8"))
                tmp = Path(tempfile.mkstemp(suffix=".json")[1])
                tmp.write_text(rendered, encoding="utf-8")
                try:
                    target.push_file(tmp, f"{mroot}/opencode.json")
                    # It carries the token that opens this member's bridge.
                    target.run(f"chmod 600 {shlex.quote(mroot)}/opencode.json")
                finally:
                    tmp.unlink(missing_ok=True)

                for src in agents:
                    body = src.read_text(encoding="utf-8")
                    if src.name == PROGRAMMER_AGENT:
                        body = programmer_persona(body, member in programmer_coders(cfg))
                    body = apply_household_language(body, cfg)
                    # opencode's own per-agent model selection. The line is
                    # dropped rather than left empty when no model is named:
                    # `model:` with nothing after it is a parse error, and an
                    # agent that fails to parse is one opencode does not list --
                    # which the portal reads as "not ready" and quietly answers
                    # on the assistant instead.
                    body = (body.replace("{{OPENCODE_MODEL}}", chosen) if chosen
                            else re.sub(r"^model: \{\{OPENCODE_MODEL\}\}\n", "",
                                        body, flags=re.M))
                    digest.update(src.name.encode("utf-8"))
                    digest.update(body.encode("utf-8"))
                    tmp = Path(tempfile.mkstemp(suffix=".md")[1])
                    tmp.write_text(body, encoding="utf-8")
                    try:
                        target.push_file(tmp, f"{mroot}/agents/{src.name}")
                    finally:
                        tmp.unlink(missing_ok=True)

                # Where this member's unit finds its port and its config. The
                # unit itself is a template instantiated per member, so this is
                # the only per-member thing it has to be told.
                instance_env = (
                    f"# Written by ./home-stack deploy for {member}.\n"
                    f"OPENCODE_SERVE_PORT={base + index}\n"
                    f"OPENCODE_CONFIG={mroot}/opencode.json\n"
                    f"OPENCODE_CONFIG_DIR={mroot}\n"
                    # What the portal and Caddy present (derive_opencode_password).
                    # OpenCode 2 makes up its own at every start without it.
                    + (f"OPENCODE_SERVER_PASSWORD={server_password}\n"
                       if server_password else ""))
                digest.update(instance_env.encode("utf-8"))
                inst = Path(tempfile.mkstemp(suffix=".env")[1])
                inst.write_text(instance_env, encoding="utf-8")
                dest_inst = f"{cfgroot}/home-stack/opencode-serve-{member}.env"
                try:
                    target.push_file(inst, dest_inst)
                    # It carries the server's password now.
                    target.run(f"chmod 600 {shlex.quote(dest_inst)}")
                finally:
                    inst.unlink(missing_ok=True)

                # `--user`, and best effort. A household that has not installed
                # the units yet is not a failed deploy: the Programmer simply
                # stays on the assistant, which is what the portal's own
                # readiness check already decides.
                # `enable` then `restart`, and both are needed. `enable --now`
                # does not restart a unit that is already running, so it would
                # leave the old configuration serving; `restart` alone starts
                # it now and never again after a reboot. Enabling is idempotent.
                if not serve_needed:
                    # Its files stay -- omp reads the same member directory --
                    # but the server itself is stopped and kept from coming
                    # back at the next boot.
                    target.run(f"systemctl --user disable --now opencode-serve@{member} "
                               f">/dev/null 2>&1", check=False)
                    stopped.append(member)
                    continue
                target.run(f"systemctl --user enable opencode-serve@{member}",
                           check=False)

                # Restart only when something this server reads at startup
                # actually changed, or when it is not running. The marker holds
                # the digest of what was last written; `is-active` is asked as
                # well, because a matching marker in front of a stopped server
                # would mean never starting it again.
                marker = f"{mroot}/.config-digest"
                want = digest.hexdigest()
                seen = target.run(f"cat {shlex.quote(marker)} 2>/dev/null || true",
                                  capture=True, check=False)
                live = target.run(
                    f"systemctl --user is-active --quiet opencode-serve@{member}",
                    check=False)
                same = (getattr(seen, "stdout", "").strip() == want
                        and getattr(live, "returncode", 1) == 0)
                if same:
                    unchanged.append(member)
                    continue
                if mismatch:
                    # Restarting would only start the crash loop, or a server
                    # the portal cannot speak to. Said once, below.
                    failed.append(member)
                    continue

                restarted = target.run(
                    f"systemctl --user restart opencode-serve@{member}",
                    check=False)
                ok_now = getattr(restarted, "returncode", 1) == 0
                (started if ok_now else failed).append(member)
                # Written after the restart, not before: a marker recorded for a
                # restart that failed would tell the next deploy there was
                # nothing to do, and the server would go on serving the old
                # configuration with nothing saying so.
                if ok_now:
                    target.run(
                        f"printf %s {shlex.quote(want)} > {shlex.quote(marker)}",
                        check=False)

            if fallback.get("harness") == "omp":
                write_omp_serve(target, cfg, cfgroot, root, members_here, env, secrets,
                                fallback, gen, out)
            # Whoever is no longer here (a Programmer switched off, a member
            # removed, the harness moved off omp) has their unit stopped. Ports
            # are positional, so a unit left running holds the next member's
            # port and answers for them with its own MCP token and workspace.
            retire_serve_units(target, "opencode-serve", members_here, cfgroot, out)
            retire_serve_units(target, "omp-serve",
                               members_here if fallback.get("harness") == "omp" else [],
                               cfgroot, out, env_file="home-stack/omp-serve-{m}.env")

            if started:
                out.ok(f"opencode config and {len(agents)} agent(s) written for "
                       f"{', '.join(started)}; restarted")
            if unchanged:
                out.ok(f"opencode unchanged for {', '.join(unchanged)}; left "
                       f"running")
            if stopped:
                out.ok(f"opencode serve stopped for {', '.join(stopped)}: no Programmer "
                       f"model is on OpenCode Go or Zen, so nothing is routed to it")
            if failed and mismatch:
                out.warn(f"opencode-serve was not restarted for "
                         f"{', '.join(failed)}: {mismatch}")
            elif failed:
                out.warn(
                    f"opencode-serve did not restart for {', '.join(failed)} -- "
                    f"it reads its config only at startup, so the Programmer "
                    f"keeps whatever it had. "
                    f"{_opencode_restart_remedy(target)}")

        if unit.get("portal_dashboard"):
            dest = interpolate(unit["portal_dashboard"], cfg)
            target.run(f"mkdir -p {shlex.quote(str(Path(dest).parent))}")
            # The directory docker leaves behind on a first deploy, cleared
            # here because this file is the deployer's own and nothing else
            # writes it. `rmdir`, not `rm -rf`: it removes exactly the empty
            # directory that is the symptom and refuses anything else, so a
            # household that put something at this path keeps it and gets the
            # error from push_file instead of losing it.
            target.run(f"test -d {shlex.quote(dest)} && "
                       f"rmdir {shlex.quote(dest)} || true", check=False)
            rendered = build_portal_dashboard(cfg, plugins)
            tmp = Path(tempfile.mkstemp(suffix=".json")[1])
            tmp.write_text(rendered, encoding="utf-8")
            try:
                target.push_file(tmp, dest)
            finally:
                tmp.unlink(missing_ok=True)
            tiles = sum(len(g) for g in
                        json.loads(rendered)["groups"].values())
            out.ok(f"{tiles} dashboard tile(s) generated")

        for net in unit.get("pre_create_networks", []):
            # `docker compose config` does not verify that an external network
            # exists; `up` aborts on a fresh host. Creating it is idempotent.
            target.run(
                f"docker network inspect {shlex.quote(net)} >/dev/null 2>&1 || "
                f"docker network create {shlex.quote(net)}"
            )
            out.ok(f"network {net} present")

        # The generated overlay, rendered from *this* config before the tree is
        # staged or pushed. compose_files_for() renders it too, but that runs
        # after the push -- so every deploy shipped whatever file the checkout
        # held beforehand. On 2026-09-12 that was a two-member file a test run
        # had left there: `up --remove-orphans` removed three members'
        # assistants and a WhatsApp bridge, the deploy said "5 member
        # profile(s) generated" and went green, and the correct file was
        # rendered into the checkout a moment too late to matter. The same
        # order meant a newly added member got a container only on the
        # *second* deploy.
        ensure_generated_compose(unit, cfg)

        assets = unit.get("assets", [])
        # `model_config:` names a JSON file inside this unit's tree whose model
        # choices come from `assistant.models`. It is patched in the staging
        # copy, never in the checkout: the file in git is the documented
        # default, and a deploy that rewrote it would turn every deploy into a
        # dirty working tree.
        model_files = unit.get("model_config") or []
        if isinstance(model_files, str):
            model_files = [model_files]

        # A plugin's floor copy of the skill its service serves. It goes into
        # the *builtin* skills directory, which SkillsLoader consults last:
        # workspace beats remote beats builtin, so a floor copy in the workspace
        # would permanently defeat the live version the service is serving.
        floors = (contributions.get("floors") or []) if unit.get("skill_floors") else []

        # Contributed variables have to reach the *container*, not just the
        # interpolation. A name the deployer exports but no compose service
        # lists arrives nowhere -- that is how the Ollama endpoints once did --
        # and the core compose cannot name a household service's variables, so
        # they go in a file its services read with an optional `env_file:`.
        contributed_env = dict((contributions.get("env") or {}))
        # Per-member notification topics. A dynamic set of names cannot be
        # listed in a static compose file, which is the whole reason the
        # env_file exists -- the same escape hatch plugin contributions use.
        if unit.get("member_ntfy_topics"):
            contributed_env.update(member_notification_topics(cfg))
        if contributions.get("skills"):
            contributed_env["NANOBOT_SKILL_SERVICES"] = skill_services_value(
                contributions["skills"])
        wants_env_file = bool(contributed_env) and unit.get("contributions_env_file")

        if (assets or model_files or floors or wants_env_file
                or unit.get("when_service") or unit.get("assistant_name_in")):
            staging = Path(tempfile.mkdtemp(prefix="home-stack-"))
            try:
                shutil.copytree(local_dir, staging / "src", symlinks=True,
                                ignore=shutil.ignore_patterns(
                                    ".git", "__pycache__", "node_modules", ".venv"))
                # The assistant's own name, in whatever this unit declares
                # mentions it. Done in the staging copy for the same reason the
                # model choices are: the checkout stays the documented default.
                if wants_env_file:
                    lines = [
                        "# Written by deploy/deploy.py from the `contributes:`",
                        "# blocks of the configured plugins. Do not edit: it is",
                        "# rewritten on every deploy.",
                    ]
                    for key in sorted(contributed_env):
                        lines.append(f"{key}={contributed_env[key]}")
                    (staging / "src" / unit["contributions_env_file"]).write_text(
                        "\n".join(lines) + "\n", encoding="utf-8")
                    out.ok(f"{len(contributed_env)} contributed variable(s) staged")

                if floors:
                    stage_skill_floors(staging / "src", unit["skill_floors"], floors)
                    out.ok(f"{len(floors)} plugin skill floor(s) staged")

                renamed = rename_assistant_in(
                    staging / "src", unit.get("assistant_name_in") or [], cfg)
                if renamed:
                    who = (cfg.get("site") or {}).get("assistant_name")
                    out.ok(f"assistant renamed to {who} in {renamed} file(s)")

                # The wiring is applied to the same files `model_config:` names,
                # so declaring one without the other is a switch that never
                # reaches a container -- green, silent, and exactly the
                # decorative-declaration failure `--check-contract` exists for.
                if unit.get("when_service") and not model_files:
                    raise DeployError(
                        f"{name}/{unit['name']}: when_service: needs a "
                        f"model_config: to write into")
                for rel in model_files:
                    target_file = staging / "src" / rel
                    if not target_file.is_file():
                        raise DeployError(
                            f"model_config names {rel}, which is not in {unit['dir']}")
                    patched = apply_model_choices(
                        target_file.read_text(encoding="utf-8"), cfg)
                    patched = allow_env_keys(
                        patched, contributions.get("allowed_env_keys") or [])
                    # Skills and settings that follow another service's enabled
                    # state. Same staging copy and the same reason: the file in
                    # git stays the documented default.
                    patched = apply_service_wiring(
                        patched, unit.get("when_service") or {}, cfg)
                    # MCP servers a plugin serves from its own container, while
                    # that container is switched on.
                    patched = add_plugin_mcp_servers(
                        patched, contributions.get("mcp_servers") or {}, cfg)
                    patched = apply_household_language(patched, cfg)
                    patched = apply_site_timezone(patched, cfg)
                    target_file.write_text(patched, encoding="utf-8")
                # The prompt files beside it. They are shipped English and
                # redistributable, so the language cannot be written into them
                # -- it is this household's, filled in on the way to the
                # container. Only files that carry the token are rewritten.
                for prompt_file in sorted((staging / "src").rglob("*.md")):
                    before = prompt_file.read_text(encoding="utf-8")
                    after = apply_household_language(before, cfg)
                    if after != before:
                        prompt_file.write_text(after, encoding="utf-8")
                if model_files:
                    chosen = (cfg.get("assistant") or {}).get("models") or {}
                    out.ok(f"{len(chosen)} model choice(s) applied to "
                           f"{len(model_files)} config file(s)")
                for asset in assets:
                    src = ROOT / asset["from"]
                    if not src.exists():
                        raise DeployError(f"asset {asset['from']} does not exist")
                    dst = staging / "src" / asset["to"]
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if src.is_dir():
                        # The same exclusions a push uses. Without them an
                        # asset carries .git, every __pycache__, and -- the one
                        # that matters -- any `.env` or `secrets/` under the
                        # tree, straight into an image layer.
                        shutil.copytree(
                            src, dst, dirs_exist_ok=True, symlinks=True,
                            ignore=shutil.ignore_patterns(*TREE_EXCLUDES))
                    else:
                        shutil.copy2(src, dst)
                out.ok(f"{len(assets)} asset(s) staged into the build context")
                target.push(staging / "src", remote_dir)
            finally:
                shutil.rmtree(staging, ignore_errors=True)
        else:
            target.push(local_dir, remote_dir)
        # An image built from another tree gets that tree at its context.
        push_image_sources(unit, cfg, contributions, target, remote_dir, out)

        # A unit may stack an override on a base file -- `compose:` accepts a
        # list. The local proxy's file is an override and was deployed alone,
        # which is a service with no image and no build: undeployable, and
        # nothing said so until `up`.
        compose_files = compose_files_for(unit, cfg)
        # Compose profiles, from the members the config actually lists. The
        # per-member services are gated on these: a compose file that hardcodes
        # five instances would otherwise start all five on a two-person
        # install, three of them with no API secret and nothing to do but
        # restart-loop.
        if unit.get("member_profiles_gate"):
            # From the renderer, so that what is asked for and what exists are
            # the same list. A profile compose does not know is not an error:
            # it starts nothing, says nothing and exits 0.
            wanted = _generator("compose_members").profiles(cfg)
            if wanted:
                env["COMPOSE_PROFILES"] = ",".join(wanted)

        files_flags = " ".join(f"-f {shlex.quote(f)}" for f in compose_files)

        # Compose names a project after its directory unless told otherwise,
        # and the directory here is the *unit* name. Two services with a unit
        # called `local` therefore shared one project -- and every `up` runs
        # `--remove-orphans`, which deletes containers in the project that the
        # current files do not define. Deploying the portal destroyed the chat
        # proxy and deploying the chat proxy destroyed the portal, each one
        # reporting success. `<service>-<unit>` is unique by construction.
        project = unit.get("compose_project") or f"{name}-{unit['name']}"
        # Into `env`, not only onto the compose command line. A `pre:` script
        # that touches a compose-managed resource has to name it the same way
        # compose does, and the only way it can know the project is to be told:
        # local-cert.sh guessed `basename $PWD` -- correct until the rename
        # above made the project `<service>-<unit>` -- and wrote the proxy's
        # certificate into `proxy_proxy-certs` while Caddy mounted
        # `home-core-proxy_proxy-certs`. Caddy then crash-looped on a missing
        # /certs/fullchain.pem that had in fact been generated, one volume over.
        env["COMPOSE_PROJECT_NAME"] = project
        compose = (f"COMPOSE_PROJECT_NAME={shlex.quote(project)} "
                   f"docker compose {files_flags}")

        # One-time: containers created under the old bare-unit-name project are
        # invisible to the new one, so they keep running and hold the ports and
        # names the new ones need. Scoped by -f to this unit's own services, so
        # it can only remove what this unit created.
        # Only for units this package shipped. The legacy project name is the
        # bare unit name, which for a plugin is a name this deployer has never
        # used -- and `down` on it would reach for whatever unrelated project a
        # household happens to have called `app` or `web`. A plugin has no
        # history here to migrate.
        legacy = unit["name"] if not unit.get("_root") else project
        if legacy != project:
            target.run(f"COMPOSE_PROJECT_NAME={shlex.quote(legacy)} "
                       f"docker compose {files_flags} down --remove-orphans",
                       cwd=remote_dir, env=env, check=False)
            migrate_compose_volumes(unit, compose_files, legacy, project, target)

        target.run(f"{compose} config -q", cwd=remote_dir, env=env)
        out.ok("compose file valid")

        # Every image first, then the tests. A unit whose suite lives in a test
        # stage (`image_build: [... {target: test}]`) names that stage's tag as
        # `test.image`, and the tests used to run *before* this build: they
        # checked whatever the previous deploy had left under that tag, so a
        # change was gated on the last version's suite, and once that image had
        # been pruned every deploy of the unit failed with "tests failed before
        # deploy" on a missing image. Retagging before the gate leaves the
        # running containers alone -- they hold the old image by id until `up`
        # -- which is what `build: true` below has always done.
        # What every tag this deploy is about to move points at now, so a red
        # test run can put them back (restore_image_tags).
        test = unit.get("test")
        tags_before: dict[str, str | None] = {}
        if test:
            tags = unit_image_tags(unit)
            if unit.get("build", False):
                listed = target.run(f"{compose} config --images", cwd=remote_dir, env=env,
                                    check=False, capture=True)
                tags += [t for t in (listed.stdout or "").split() if t not in tags]
            tags_before = image_ids(target, tags, remote_dir)
        # Build and gate as one: any way out of here before the tests pass --
        # a red suite, a second image failing to build, `compose build`
        # failing, the test run itself raising -- puts the tags back.
        try:
            build_unit_images(unit, target, remote_dir, env, out, cfg=cfg)

            # Tests run against the built image before it replaces the running
            # one, so a red run stops the house getting the change rather than
            # reporting on it afterwards.
            if test and unit.get("build", False):
                target.run(f"{compose} build", cwd=remote_dir, env=env)
                out.ok("image built")
            if test:
                if test.get("host"):
                    cmd = " ".join(shlex.quote(c) for c in test["command"])
                else:
                    mount = test.get("mount", {})
                    mount_flag = (
                        f"-v {shlex.quote(remote_dir + '/' + mount['from'])}:{mount['to']}:ro"
                        if mount else ""
                    )
                    cmd = (
                        f"docker run --rm {mount_flag} {shlex.quote(test['image'])} "
                        + " ".join(shlex.quote(c) for c in test["command"])
                    )
                result = target.run(cmd, cwd=remote_dir, env=env, check=False, capture=True)
                if result.returncode != 0 and not target.dry_run:
                    raise DeployError(
                        f"tests failed before deploy; the running service was not "
                        f"touched and its image tags were put back\n"
                        f"    {failed_test_output(result.stdout or '')}"
                    )
                out.ok("tests passed")
        except BaseException:
            if tags_before and not target.dry_run:
                restore_image_tags(target, tags_before, remote_dir, out)
            raise

        for container in unit.get("pre_remove_containers", []):
            # Container names are global, not project-scoped: one created by
            # hand or under another project name is invisible to `down` and
            # makes `up` fail on a name conflict.
            target.run(f"docker rm -f {shlex.quote(container)} 2>/dev/null || true",
                       cwd=remote_dir, check=False)

        if unit.get("pre"):
            target.run(unit["pre"], cwd=remote_dir, env=env)
            out.ok(f"{unit['pre']} done")

        if unit.get("pull"):
            target.run(f"{compose} pull", cwd=remote_dir, env=env)

        up = f"{compose} up -d --remove-orphans"
        if unit.get("build", False):
            up += " --build"
        target.run(up, cwd=remote_dir, env=env)
        out.ok("containers up")

        if unit.get("verify"):
            verify(target, unit["verify"], cfg, env, remote_dir)

        # After the local copy is verified: a page that does not start at home
        # has no business being published.
        if unit.get("publish"):
            publish_entry_page(target, unit, cfg, secrets, remote_dir)


# --------------------------------------------------------------------------
# Ordering
# --------------------------------------------------------------------------

def order_services(names: list[str], manifest: dict) -> list[str]:
    """Topological order over `depends_on`, stable otherwise."""
    services = manifest["services"]
    ordered: list[str] = []
    seen: set[str] = set()

    def visit(name: str, trail: tuple[str, ...] = ()) -> None:
        if name in seen:
            return
        if name in trail:
            raise DeployError(
                "dependency cycle: " + " -> ".join(trail + (name,))
            )
        for dep in services.get(name, {}).get("depends_on", []):
            if dep in services:
                visit(dep, trail + (name,))
        seen.add(name)
        ordered.append(name)

    for name in names:
        visit(name)
    return ordered


# --------------------------------------------------------------------------

COMPOSE_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(:?[-?][^}]*)?\}")


def compose_refs(text: str) -> list[tuple[str, str]]:
    """`(name, modifier)` for every `${VAR}` in *text*, nested ones included.

    `COMPOSE_VAR` stops at the first `}`, so in `${A:-${B:-x}/v1}` it sees A
    with a modifier of `:-${B:-x` and never B. Compose resolves both, so a
    check that reads only the outer name misses a variable the container
    really receives -- the inner one is scanned out of the modifier here.
    """
    out = []
    for name, rest in COMPOSE_VAR.findall(text):
        out.append((name, rest))
        if "${" in rest:
            out.extend(compose_refs(rest + "}"))
    return out


def compose_variables(path: Path) -> dict[str, str]:
    """Every ${VAR} a compose file reads, and how it behaves when unset.

    `bare` resolves to the empty string, which is the dangerous case: an empty
    credential fails as an outage and an empty path can fall back to somewhere
    inside the deploy tree. `default` and `guarded` are self-describing.
    """
    # Comments are stripped first: a `${VAR}` inside a comment explaining why
    # something is *not* a variable any more was reported as unsupplied.
    text = "\n".join(
        re.sub(r"(?<!\$)#.*$", "", line) for line in path.read_text().splitlines()
    )
    kinds: dict[str, str] = {}
    for name, rest in compose_refs(text):
        kind = "guarded" if rest.startswith((":?", "?")) else ("default" if rest else "bare")
        # Worst case wins if one file uses a name both ways.
        if kinds.get(name) != "bare":
            kinds[name] = kind
    return kinds


def compose_service_variables(svc: dict) -> set[str]:
    """Every `${VAR}` one compose *service* reads, anywhere in its block.

    Parsed rather than grepped, for the reason `compose_variables` strips
    comments: a name mentioned in a comment explaining why it is *not* read any
    more is not read. Per service, because which container receives a variable
    is the whole question here -- `environment:` on the database says nothing
    about the container doing the dialling.

    `ports:` and `expose:` are left out on purpose. A variable there is an
    address on the *host* -- `ADMIN_BIND` is `127.0.0.1` so the admin page is
    published to this machine and nowhere else, which is the point of it -- and
    reading it as somewhere the container dials would demand an exemption for
    getting it right.
    """
    block = {k: v for k, v in svc.items() if k not in ("ports", "expose")}
    text = yaml.safe_dump(block, default_flow_style=False, allow_unicode=True)
    return {name for name, _ in compose_refs(text)}


def compose_host_aliases(svc: dict) -> set[str]:
    """The names in one service's `extra_hosts:`, list or mapping form."""
    entries = svc.get("extra_hosts") or []
    if isinstance(entries, dict):
        return {str(k) for k in entries}
    return {str(e).split(":", 1)[0].strip() for e in entries if isinstance(e, str)}


def compose_env_files(svc: dict) -> set[str]:
    """The `env_file:` paths one service reads, in any of compose's spellings."""
    entries = svc.get("env_file") or []
    if isinstance(entries, str):
        entries = [entries]
    names = set()
    for entry in entries:
        if isinstance(entry, str):
            names.add(entry)
        elif isinstance(entry, dict) and entry.get("path"):
            names.add(str(entry["path"]))
    return names


def is_loopback_address(value: str) -> bool:
    """Is this value an address that means "me"?

    Both spellings the manifest can produce: a bare host (`MQTT_BROKER`,
    `FILE_SHARE_HOST`, `SMB_HOST` -- the conventions in docs/mqtt-conventions.md
    are host-only on purpose) and a URL of any scheme, `mqtt://` and `ws://`
    included. Anchored on `_LOOPBACK` so there is one list rather than one per
    check -- an earlier version matched `https?://` only, and the bare hosts
    beside the URLs it did catch had the identical bug with no diagnostic.
    """
    text = value.strip()
    if text.lower() in _LOOPBACK:
        return True
    if "://" not in text:
        return False
    try:
        host = urlsplit(text).hostname
    except ValueError:          # a port that is not a number, and not ours
        return False
    return bool(host) and host.lower() in _LOOPBACK


def loopback_reachability_problems(services: dict, cfg: dict,
                                   manifest: dict | None = None) -> list[str]:
    """A bridge-networked container handed a loopback address reaches nothing.

    On the default one-PC install every role is 127.0.0.1. On the host that is
    right -- ssh, rsync and a verify `curl` all mean this machine -- and for a
    service on host networking it is right too. Inside a bridge-networked
    container it is the container itself, so the URL connects to nothing and
    the caller reports the service as down.

    That is what `from_container` is for, and this is what stops the two being
    confused again. Checked here as well as in test_deploy.py so a plugin is
    held to it too -- both its own units and what it contributes to a core
    service, which is where docs/plugins.md actually shows an author writing an
    address. A household service dialing 127.0.0.1 from its own container fails
    exactly the same way.
    """
    problems = []
    for name, spec in services.items():
        # The same filter the rest of cmd_check_contract applies. A service the
        # household switched off has no containers, so holding its units to a
        # rule about containers only blocks a deploy over a unit that will
        # never exist.
        if name != "admin" and not (
                (cfg.get("services") or {}).get(name) or {}).get("enabled", True):
            continue
        for unit in spec.get("units", []) or []:
            where = f"{name}/{unit['name']}"
            parsed: dict = {}
            for filename in compose_files_for(unit, cfg):
                path = unit_dir(unit) / filename
                if not path.exists():
                    continue
                try:
                    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                except yaml.YAMLError as exc:
                    # Reported, not skipped: a file this cannot read is the one
                    # most likely to be wrong, and a silent `continue` here is
                    # the `|| echo` of a health check.
                    problems.append(
                        f"{where}: {filename} is not valid YAML, so nothing "
                        f"here could be checked ({exc.__class__.__name__})")
                    continue
                for svc_name, svc in (doc.get("services") or {}).items():
                    if isinstance(svc, dict):
                        parsed.setdefault(svc_name, {}).update(svc)

            try:
                env = interpolate(unit.get("env") or {}, cfg)
            except DeployError as exc:
                problems.append(f"{where}: {str(exc).splitlines()[0]}")
                continue

            # What a plugin adds to this service. It is the one place
            # docs/plugins.md actually shows an author writing an address, and
            # it reaches the container through `env_file:` rather than as
            # `${VAR}` -- so without both halves of this a contributed
            # `http://127.0.0.1:8095` would sail through the check that exists
            # for it.
            contributed: dict = {}
            if manifest is not None:
                try:
                    contributed = (plugin_contributions(manifest, name, cfg)
                                   .get("env") or {})
                except DeployError as exc:
                    problems.append(f"{where}: {str(exc).splitlines()[0]}")
            contributions_file = unit.get("contributions_env_file")

            # Variables that are the service's *own* address rather than
            # something it dials. Loopback is right for those on a one-PC
            # install -- they end up in links a person clicks from that
            # machine -- and the gateway name would be wrong. Declared with a
            # reason, like `status_only:` on a verify check -- and, like it,
            # checked, so a rename cannot leave an exemption standing over a
            # variable that no longer exists.
            self_urls = unit.get("self_urls") or {}
            for key in sorted(self_urls):
                if key not in env:
                    problems.append(
                        f"{where}: self_urls exempts {key}, which this unit's "
                        f"env: does not set")

            # Per service, not per unit. Network mode, the aliases in
            # `extra_hosts:` and the variables read are all attributes of one
            # compose service: a host-networked sidecar does not make its
            # bridge-networked neighbours safe, and an alias declared on the
            # database does not help the container doing the dialling.
            for svc_name, svc in sorted(parsed.items()):
                wanted = compose_service_variables(svc)
                host_net = svc.get("network_mode") == "host"
                aliases = compose_host_aliases(svc)
                delivered = dict(env)
                if contributed and contributions_file in compose_env_files(svc):
                    delivered.update(contributed)
                    wanted |= set(contributed)
                for key, value in sorted(delivered.items()):
                    if not isinstance(value, str) or key not in wanted:
                        continue
                    if host_net:
                        # Loopback is the host here, and right. The gateway
                        # name is the error: a host-networked container has no
                        # docker DNS, so it resolves nowhere.
                        if CONTAINER_GATEWAY in value:
                            problems.append(
                                f"{where}: {svc_name} is on host networking and "
                                f"{key} is {value}; {CONTAINER_GATEWAY} does not "
                                f"resolve there. Use {{hosts.<role>.address}}")
                        continue
                    if key not in self_urls and is_loopback_address(value):
                        problems.append(
                            f"{where}: {key} is {value}, which inside {svc_name} "
                            f"is {svc_name}. Use {{hosts.<role>.from_container}}")
                    if CONTAINER_GATEWAY in value and CONTAINER_GATEWAY not in aliases:
                        problems.append(
                            f"{where}: {svc_name} is given {key}={value} but "
                            f"declares no `extra_hosts: {CONTAINER_GATEWAY}:"
                            f"host-gateway`")
    return problems


def manifest_invariants(services: dict) -> list[str]:
    """Everything a manifest can get wrong without any config or secrets.

    Split out of the deployer's own test so that `--check-contract` can run it
    over the *merged* set. The tests read deploy/manifest.yml from disk, which
    means a plugin's units would have escaped every one of these -- and R2's
    whole promise is that a plugin service is indistinguishable from a shipped
    one downstream.

    Returns problems; an empty list is a pass.
    """
    problems = []
    projects: dict[str, str] = {}

    for svc, spec in services.items():
        # `state:` belongs to a unit. Declared one level up the deployer
        # silently ignores it -- no directory created, no guard_state_paths(),
        # and whatever the compose file falls back to is where it writes.
        if "state" in spec:
            problems.append(f"{svc}: declares state outside a unit")

        for unit in spec.get("units", []) or []:
            where = f"{svc}/{unit.get('name', '?')}"

            entries = unit.get("compose", "docker-compose.yml")
            if isinstance(entries, str):
                entries = [entries]
            files = []
            for entry in entries:
                filename = entry if isinstance(entry, str) else entry.get("file")
                if not filename or not (unit_dir(unit) / filename).exists():
                    problems.append(f"{where}: no compose file {filename}")
                    continue
                if isinstance(entry, dict) and not entry.get("when"):
                    problems.append(f"{where}: overlay {filename} has no `when:`")
                files.append(filename)

            # Two units sharing a Compose project means `up --remove-orphans`
            # in one deletes the other's containers -- green, both times.
            project = unit.get("compose_project") or f"{svc}-{unit.get('name')}"
            if project in projects:
                problems.append(
                    f"{where} and {projects[project]} share compose project {project}")
            projects[project] = where

            text = ""
            for filename in files:
                text += (unit_dir(unit) / filename).read_text(encoding="utf-8")

            # A unit whose services are *rendered* has half its compose file in
            # a Python module, and every check below reads only the declared
            # ones. The per-member assistants are the whole of that: they mount
            # `${CODE_WORKSPACE_DIR}` and nothing in `compose:` mentions it, so
            # moving the code broker into its own unit made a correct `state:`
            # entry look decorative. Rendering it here is not an option --
            # this function takes no config on purpose, so that a plugin's units
            # face the same checks with nothing configured -- but the renderer's
            # own source carries the variable names as literals, which is the
            # thing being asked about. Read them from there.
            gen = unit.get("generated_compose")
            if gen and gen in GENERATORS:
                module = Path(__file__).resolve().parent / f"{GENERATORS[gen]}.py"
                if module.exists():
                    text += module.read_text(encoding="utf-8")

            # A `state:` entry names a variable so a compose file can mount it.
            # When nothing reads that name the declaration is decorative: the
            # deployer creates, guards and documents one directory while the
            # container writes to another.
            for state in unit.get("state", []) or []:
                var = state.get("env")
                if var and "${" + var not in text:
                    problems.append(
                        f"{where}: state {state.get('path')} is exported as "
                        f"{var}, which no compose file reads")

            # An `env:` name nothing on the other side reads. The deployer
            # exports it, no compose file lists it, and no script in the unit
            # mentions it -- so it reaches nothing, and the setting it came
            # from does nothing. Thirty of these had accumulated, and one of
            # them mattered: the portal reads WHISPER_URL and never received
            # it, so transcription fell back to `whisper.home`, a name
            # this stack does not resolve.
            #
            # A name may be read by a `pre:` script rather than by a container,
            # which is why the whole unit directory counts and not just the
            # compose files.
            # A generated compose file (the per-member blocks) is git-ignored
            # and written at deploy time, so a fresh checkout has none on disk
            # and every key it reads looked unread. What it *would* say is
            # rendered here, from the shipped example config.
            tree = generated_compose_text(unit)
            for path in sorted(unit_dir(unit).rglob("*")):
                if path.is_file() and path.suffix in {
                        ".yml", ".yaml", ".py", ".sh", ".js", ".php", ".json", ""}:
                    try:
                        tree += path.read_text(encoding="utf-8", errors="ignore")
                    except OSError:
                        pass
            for name in sorted(unit.get("env") or {}):
                if name not in tree:
                    problems.append(
                        f"{where}: exports {name}, which nothing in "
                        f"{unit['dir']} reads")

            for check in unit.get("verify", []) or []:
                # A check is run from inside the pushed unit directory, which
                # holds the *contents* of `dir:`.
                script = check.get("script")
                if script and not (unit_dir(unit) / script).exists():
                    problems.append(f"{where}: verify script {script} does not exist")
                # A bare status code passes against a redirect to a login page
                # and against a 404 handler that returns 200.
                if "http" in check and not (
                        {"expect_json", "expect", "expect_status", "status_only"}
                        & set(check)):
                    problems.append(
                        f"{where}: {check['http']} asserts nothing a request can fail")
    return problems


def cmd_check_contract(cfg: dict, manifest: dict, secrets: dict) -> int:
    """Assert that what the deployer exports covers what compose interpolates.

    This exists because it did not, and nothing noticed: `docker compose
    config -q` exits 0 on an unset variable, so a bind mount silently pointed
    at a relative path inside the tree the deployer rsyncs with --delete. That
    is the shape of four separate outages in the stack this came from.
    """
    problems = 0
    checked = 0

    # The admin page holds the docker socket, the secrets file and a Deploy
    # button, and the proxies answer from outside the house. Nothing may route
    # one to the other. Checked here so it is asserted on demand and before a
    # deploy, rather than being a rule people remember.
    for problem in admin_is_not_proxied(cfg):
        out.fail(problem)
        problems += 1

    # all_services, not manifest["services"]: the optional cloud proxy was
    # never contract-checked, and its missing SESSION_SIGNING_KEY mapping
    # shipped a container that raises at import. Built once -- it re-runs the
    # plugin name-collision merge every time it is called.
    services = all_services(manifest, cfg)

    # The config-free invariants, over the merged set so a plugin's units are
    # held to them too.
    for problem in manifest_invariants(services):
        print(f"  {problem}")
        problems += 1

    for problem in loopback_reachability_problems(services, cfg, manifest):
        print(f"  {problem}")
        problems += 1

    for name, spec in services.items():
        if name != "admin" and not ((cfg.get("services") or {}).get(name) or {}).get("enabled", True):
            continue
        for unit in spec.get("units", []):
            files = compose_files_for(unit, cfg)
            missing_files = [f for f in files if not (unit_dir(unit) / f).exists()]
            if missing_files:
                print(f"  {name}/{unit['name']}: no {', '.join(missing_files)}")
                problems += 1
                continue
            compose = unit_dir(unit) / files[0]
            checked += 1
            try:
                env = collect_env(spec, unit, secrets, cfg,
                                  plugin_contributions(manifest, name, cfg))
            except DeployError as exc:
                print(f"  {name}/{unit['name']}: {exc}".split("\n")[0])
                problems += 1
                continue

            declared = spec.get("secrets", {}) or {}
            members = member_ids(cfg)
            optional = set(declared.get("optional", [])) | set(
                expand_per_member(declared.get("per_member", []), members)) | set(
                expand_per_member(
                    [f"{k}_{{M}}" for k in plugin_contributions(
                        manifest, name, cfg).get("member_secrets") or []],
                    members))

            wanted = {}
            for f in files:
                for var, kind in compose_variables(unit_dir(unit) / f).items():
                    if wanted.get(var) != "bare":
                        wanted[var] = kind
            # A key the service declares optional is deliberately unset when its
            # feature is off; that is a decision, not an omission. Anything else
            # unguarded is a variable nothing in the package knows about.
            unsupplied = [v for v, kind in sorted(wanted.items())
                          if v not in env and kind == "bare" and v not in optional]
            if unsupplied:
                print(f"  {name}/{unit['name']}: {len(unsupplied)} unguarded "
                      f"variable(s) nothing supplies")
                for var in unsupplied:
                    print(f"      {var}")
                problems += len(unsupplied)

            # A relative bind mount resolves inside the directory push() sends
            # with --delete, so the container's state is destroyed by the next
            # deploy. Declared state paths are absolute and guarded elsewhere;
            # this catches the ones the manifest never declared.
            try:
                doc = yaml.safe_load(compose.read_text()) or {}
            except yaml.YAMLError:
                doc = {}
            for svc_name, svc in (doc.get("services") or {}).items():
                for vol in svc.get("volumes") or []:
                    if not isinstance(vol, str) or ":" not in vol:
                        continue
                    parts = vol.split(":")
                    src, mode = parts[0], (parts[2] if len(parts) > 2 else "")
                    shipped = (compose.parent / src).exists() if src.startswith(".") else False
                    if src.startswith(("./", "../")):
                        # A read-only mount of a file that ships with the service
                        # is configuration, not state: the deploy is supposed to
                        # replace it. Everything else relative is state that a
                        # re-deploy would destroy.
                        if mode == "ro" and shipped:
                            continue
                        print(f"  {name}/{unit['name']}: {svc_name} mounts {src} "
                              f"- relative, so a re-deploy destroys it")
                        problems += 1
                    elif src.startswith("${"):
                        var = COMPOSE_VAR.match(src)
                        if var and var.group(1) not in env:
                            dflt = (var.group(2) or "")[2:]
                            if dflt.startswith("."):
                                print(f"  {name}/{unit['name']}: {svc_name} mounts "
                                      f"{src} - unset, falls back inside the deploy tree")
                                problems += 1

            # A `state:` entry names a variable so the compose file can mount
            # it. When the compose file never reads that name, the declaration
            # is decorative: the deployer creates and guards one directory
            # while the container writes somewhere else entirely. That is what
            # `~/nanobot-users` was -- the real state sat outside `paths.state`,
            # so `guard_state_paths()` was inspecting a path nothing used,
            # `docs/backups.md` documented empty directories, and the init
            # container chowned a tree no container ever mounted.
            for entry in unit.get("state", []) or []:
                var = entry.get("env")
                if var and var not in wanted:
                    print(f"  {name}/{unit['name']}: state {entry['path']} is "
                          f"exported as {var}, which no compose file reads")
                    problems += 1

            # An external network nothing creates fails `up` on a fresh host,
            # and `config -q` does not check for it.
            for net_name, net in (doc.get("networks") or {}).items():
                if isinstance(net, dict) and net.get("external"):
                    if not any(u.get("pre_create_networks") for u in spec.get("units", [])):
                        print(f"  {name}/{unit['name']}: network {net_name!r} is "
                              f"external and nothing creates it")
                        problems += 1

    if problems:
        print(f"\n{problems} contract problem(s) across {checked} unit(s)")
        return 1
    print(f"contract ok: {checked} unit(s), every compose variable supplied")
    return 0


def cmd_list(cfg: dict, manifest: dict) -> int:
    print(f"{'service':<16} {'role':<9} {'state':<9} description")
    print("-" * 78)
    for name, spec in manifest["services"].items():
        svc = (cfg.get("services") or {}).get(name) or {}
        enabled = name == "admin" or svc.get("enabled", True)
        role = spec.get("role", svc.get("host", "?"))
        state = "always" if name == "admin" else ("enabled" if enabled else "off")
        print(f"{name:<16} {role:<9} {state:<9} {spec.get('description', '')}")

    vps = cfg.get("cloud", {}).get("vps", {})
    if manifest.get("optional_services"):
        print()
        if vps.get("enabled") and not vps.get("managed", True):
            print("optional (a VPS is configured, and not deployed from here "
                  "-- cloud.vps.managed):")
        else:
            print("optional (off unless cloud.vps.enabled):")
        for name, spec in manifest["optional_services"].items():
            state = "enabled" if vps.get("enabled") else "off"
            print(f"{name:<16} {'vps':<9} {state:<9} {spec.get('description', '')}")

    # Named as plugins rather than folded in with the rest: which services this
    # package ships and which the household brought is the first thing somebody
    # reading this list needs to know.
    for plugin in manifest.get("_plugins") or []:
        services = (plugin["doc"].get("services") or {})
        if not services:
            continue
        print()
        print(f"plugin {plugin['name']} ({plugin['root']}):")
        for name, spec in services.items():
            svc = (cfg.get("services") or {}).get(name) or {}
            state = "enabled" if svc.get("enabled", True) else "off"
            role = spec.get("role", "?")
            print(f"{name:<16} {role:<9} {state:<9} {spec.get('description', '')}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Deploy the home stack.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("\n\n", 1)[1],
    )
    parser.add_argument("services", nargs="*",
                        help="service names, or 'all', or 'list'")
    parser.add_argument("--dry-run", action="store_true",
                        help="print what would happen; change nothing")
    parser.add_argument("--only", metavar="UNIT",
                        help="deploy a single unit of a single service")
    parser.add_argument("--remote-root", default=None,
                        help="where services live on the targets "
                             "(default: ~/.local/share/home-stack)")
    parser.add_argument("--check-contract", action="store_true",
                        help="assert every compose variable is supplied; "
                             "change nothing")
    parser.add_argument("--no-color", action="store_true")
    args = parser.parse_args()

    if args.no_color:
        out.color = False

    if not args.services:
        parser.print_help()
        return 2

    try:
        # Said before anything is read out of it. Preferring the deployed copy
        # is right, and it makes an edit to the checkout do nothing -- so an
        # edit that will be ignored has to announce itself rather than be
        # discovered later by its absence.
        divergence = config_divergence()
        if divergence:
            out.warn(divergence)

        cfg = load_yaml(CONFIG)
        apply_service_renames(cfg)
        add_new_services(cfg)
        apply_config_defaults(cfg)
        warn_admin_exposure(cfg, args.services)
        manifest = load_yaml(MANIFEST)
        manifest["_plugins"] = load_plugins(cfg)

        if args.services == ["list"]:
            return cmd_list(cfg, manifest)

        # Before anything is deployed, because a service brought up against a
        # path whose contents have not arrived yet writes a fresh empty state
        # and the old one is orphaned -- which is the failure this exists for.
        #
        # `dry_run` reaches it, because `--dry-run` and `plan` promise to change
        # nothing and this is the most changing thing in the package. It still
        # *checks*: a plan that said nothing about an 881 MB move waiting to
        # happen would be a plan missing the only step that matters.
        for line in migrate_paths(cfg, dry_run=args.dry_run):
            out.ok(line)

        secrets = load_secrets(SECRETS)
        # Derived values the manifest reads as {derived.*}. After the secrets,
        # because the Ollama key is one of them.
        cfg = derive(cfg, secrets)
        # Before the contract check and before any deploy: a name pointing at
        # the wrong machine passes every other check this deployer has.
        check_dns_points_at_its_service(cfg, manifest)

        if args.check_contract:
            return cmd_check_contract(cfg, manifest, secrets)

        targets = build_targets(cfg, args.dry_run)
        warn_vps_is_elsewhere(cfg, targets)
        note_vps_unmanaged(cfg)

        # Owned by the deploying user, so the common case -- one machine,
        # everything on it -- needs no sudo and no ssh at all. /opt/home-stack
        # was the old default and required root to create even once, which made
        # the very first documented deploy fail on a fresh install.
        # HOME_STACK_DEPLOY_ROOT before `$HOME`, because the admin container
        # runs this and its `$HOME` is /root while the host's is somebody
        # else's. The two have to be the same string: the container mounts this
        # path at the same path inside as out, writes a service's tree into it,
        # and compose then resolves that tree's bind mounts against the host.
        remote_root = args.remote_root or os.environ.get(
            "HOME_STACK_DEPLOY_ROOT") or os.path.expanduser(
            "~/.local/share/home-stack")

        available = all_services(manifest, cfg)
        manifest = {**manifest, "services": available}

        if args.services == ["all"]:
            names = [
                n for n, s in available.items()
                if n == "admin"
                or ((cfg.get("services") or {}).get(n) or {}).get("enabled", True)
            ]
        else:
            names = args.services
            unknown = [n for n in names if n not in available]
            if unknown:
                raise DeployError(
                    f"unknown service(s): {', '.join(unknown)}. "
                    f"Try: ./home-stack list"
                )

        if args.only and len(names) != 1:
            raise DeployError("--only takes a single service")

        names = order_services(names, manifest)

        out.step(f"deploying {len(names)} service(s): {', '.join(names)}")
        if args.dry_run:
            out.warn("dry run - nothing will be changed")
        print()

        failed: list[tuple[str, str]] = []
        for name in names:
            blockers = [
                dep for dep in manifest["services"].get(name, {}).get("depends_on", [])
                if dep in {f for f, _ in failed}
            ]
            if blockers:
                # Ordering alone is not a dependency: deploying onto a service
                # that just failed produces a second, confusing failure that
                # hides the first.
                reason = f"skipped: depends on {', '.join(blockers)}, which failed"
                out.step(f"{name}")
                out.fail(reason)
                failed.append((name, reason))
                print()
                continue
            started = time.time()
            try:
                deploy_service(name, manifest["services"][name], cfg, secrets,
                               targets, args.only, remote_root,
                               manifest.get("_plugins"))
                out.ok(f"{name} done in {time.time() - started:.1f}s")
            except DeployError as exc:
                out.fail(str(exc))
                failed.append((name, str(exc)))
            print()

        if failed:
            out.fail(f"{len(failed)} of {len(names)} service(s) failed:")
            for name, reason in failed:
                print(f"      {name}: {reason.splitlines()[0]}", file=sys.stderr)
            return 1

        out.ok(f"all {len(names)} service(s) deployed and answering")
        return 0

    except DeployError as exc:
        out.fail(str(exc))
        return 1
    except KeyboardInterrupt:
        out.fail("interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
