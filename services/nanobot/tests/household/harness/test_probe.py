"""The Models page's sub-agent Test: the probe builds pi's endpoint from the
config as the gateway runs it, with ${VAR} keys filled in (2026-12-07: an
unresolved ${OPENCODE_API_KEY} went to Zen as that text, 401)."""
import json

from nanobot.household.harness import probe


def test_the_probe_resolves_the_config_before_building_the_endpoint(monkeypatch, capsys):
    import nanobot.config.loader as L
    seen = {}

    class _Stop(Exception):
        pass

    def fake_resolve(cfg):
        seen["resolved"] = True
        raise _Stop()
    monkeypatch.setattr(L, "load_config", lambda *a, **k: object())
    monkeypatch.setattr(L, "resolve_config_env_vars", fake_resolve)
    probe.main(["subagent"])
    out = capsys.readouterr().out
    assert seen.get("resolved") and "PROBE_JSON" in out
    assert json.loads(out.split("PROBE_JSON ", 1)[1])["ok"] is False
