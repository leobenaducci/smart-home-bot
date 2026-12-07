"""Discovery: what a scan creates, refreshes, and must never overwrite."""
import json

import pytest

from home_devices.registry import Candidate, Registry


def cand(key, name, area="", kind="light"):
    return Candidate(key=key, backend="ha", name=name, kind=kind, area=area,
                     entities=[{"entity_id": "light." + key.split(":")[-1], "domain": "light", "name": name}])


def test_a_new_candidate_lands_in_the_inbox(tmp_path):
    reg = Registry(tmp_path / "devices.json")
    created = reg.observe("ha", [cand("ha:device:a1", "Oficina Tomi", "Oficina")])
    assert created == ["oficina-tomi"]
    dev = reg.devices["oficina-tomi"]
    assert dev["status"] == "new"
    assert Registry.display(dev)["name"] == "Oficina Tomi"
    assert Registry.display(dev)["room"] == "Oficina"


def test_a_rescan_creates_nothing_and_keeps_what_the_household_typed(tmp_path):
    reg = Registry(tmp_path / "devices.json")
    reg.observe("ha", [cand("ha:device:a1", "Oficina Tomi", "Oficina")])
    reg.update("oficina-tomi", {"name": "Lámpara escritorio", "room": "Estudio", "status": "active"})
    assert reg.observe("ha", [cand("ha:device:a1", "Renamed in HA", "Somewhere")]) == []
    shown = Registry.display(reg.devices["oficina-tomi"])
    assert (shown["name"], shown["room"], shown["status"]) == ("Lámpara escritorio", "Estudio", "active")
    assert reg.devices["oficina-tomi"]["discovered"]["name"] == "Renamed in HA"


def test_a_device_gone_from_a_complete_scan_is_missing_not_deleted(tmp_path):
    reg = Registry(tmp_path / "devices.json")
    reg.observe("ha", [cand("ha:device:a1", "Oficina Tomi"), cand("ha:device:b2", "Luz Paula")])
    reg.observe("ha", [cand("ha:device:a1", "Oficina Tomi")])
    assert reg.devices["luz-paula"]["missing"] is True
    assert reg.devices["oficina-tomi"]["missing"] is False
    reg.observe("ha", [cand("ha:device:b2", "Luz Paula")], complete=False)
    assert reg.devices["luz-paula"]["missing"] is False


def test_an_incremental_scan_says_nothing_about_the_rest(tmp_path):
    reg = Registry(tmp_path / "devices.json")
    reg.observe("ha", [cand("ha:device:a1", "Oficina Tomi"), cand("ha:device:b2", "Luz Paula")])
    reg.observe("ha", [cand("ha:device:a1", "Oficina Tomi")], complete=False)
    assert reg.devices["luz-paula"]["missing"] is False


def test_two_devices_with_one_name_get_two_ids(tmp_path):
    reg = Registry(tmp_path / "devices.json")
    created = reg.observe("ha", [cand("ha:device:a1", "Lámpara"), cand("ha:device:b2", "Lámpara")])
    assert created == ["lampara", "lampara-2"]


def test_it_survives_a_restart(tmp_path):
    path = tmp_path / "devices.json"
    Registry(path).observe("ha", [cand("ha:device:a1", "Oficina Tomi")])
    assert "oficina-tomi" in Registry(path).devices


def test_a_damaged_file_is_refused_not_replaced(tmp_path):
    path = tmp_path / "devices.json"
    path.write_text(json.dumps(["not", "a", "registry"]))
    with pytest.raises(ValueError):
        Registry(path)
    assert json.loads(path.read_text()) == ["not", "a", "registry"]


@pytest.mark.parametrize("changes", [{"status": "deleted"}, {"kind": "toaster"}, {"id": "x"},
                                     {"position": {"x": "left"}}, {"aliases": "one"}])
def test_bad_edits_are_refused(tmp_path, changes):
    reg = Registry(tmp_path / "devices.json")
    reg.observe("ha", [cand("ha:device:a1", "Oficina Tomi")])
    with pytest.raises(ValueError):
        reg.update("oficina-tomi", changes)


# --- two backends, one device: whose name and room it carries ----------------

def wiz(mac, name="WiZ bulb e4f5"):
    return Candidate(key=f"wiz:{mac}", backend="wiz", name=name, kind="light",
                     manufacturer="WiZ", entities=[{"domain": "light", "mac": mac}])


def two_routes(reg):
    """The office downlight as both backends see it, already merged."""
    reg.observe("ha", [cand("ha:device:of1", "Oficina Tomi", area="Oficina")])
    reg.observe("wiz", [wiz("a0b1c2d3e4f5")])
    dst = reg.by_route()["ha:device:of1"]
    src = reg.by_route()["wiz:a0b1c2d3e4f5"]
    if src != dst:
        reg.merge(src, dst)
    return dst


def test_a_scan_of_the_unnamed_backend_does_not_rename_the_device(tmp_path):
    # 2026-11-30: the WiZ scan wrote "WiZ bulb e4f5" and no room over Home
    # Assistant's "Oficina Tomi" in "Oficina" every time it ran, so the
    # assistant's find("oficina") answered nothing between two HA scans.
    reg = Registry(tmp_path / "devices.json")
    dev_id = two_routes(reg)
    reg.observe("wiz", [wiz("a0b1c2d3e4f5")])
    shown = Registry.display(reg.devices[dev_id])
    assert (shown["name"], shown["room"]) == ("Oficina Tomi", "Oficina")


def test_a_rename_in_home_assistant_is_followed(tmp_path):
    reg = Registry(tmp_path / "devices.json")
    dev_id = two_routes(reg)
    reg.observe("ha", [cand("ha:device:of1", "Luz Escritorio", area="Estudio")])
    reg.observe("wiz", [wiz("a0b1c2d3e4f5")])
    shown = Registry.display(reg.devices[dev_id])
    assert (shown["name"], shown["room"]) == ("Luz Escritorio", "Estudio")


def test_the_unnamed_backend_names_a_device_nothing_else_names(tmp_path):
    reg = Registry(tmp_path / "devices.json")
    reg.observe("wiz", [wiz("b0c1d2e3f4a5", "WiZ bulb f4a5")])
    dev = reg.devices[reg.by_route()["wiz:b0c1d2e3f4a5"]]
    assert Registry.display(dev)["name"] == "WiZ bulb f4a5"


def test_what_the_household_typed_still_wins_over_every_backend(tmp_path):
    reg = Registry(tmp_path / "devices.json")
    dev_id = two_routes(reg)
    reg.update(dev_id, {"name": "Luz Paula", "room": "Living"})
    reg.observe("ha", [cand("ha:device:of1", "Luz Escritorio", area="Estudio")])
    shown = Registry.display(reg.devices[dev_id])
    assert (shown["name"], shown["room"]) == ("Luz Paula", "Living")


# --- accept: everything found is usable at once -------------------------------

def test_by_default_a_new_device_waits_in_the_inbox(tmp_path):
    reg = Registry(tmp_path / "devices.json")
    reg.observe("ha", [cand("ha:device:n1", "Oficina Tomi")])
    assert reg.devices["oficina-tomi"]["status"] == "new"


def test_accept_all_makes_a_found_device_active(tmp_path):
    reg = Registry(tmp_path / "devices.json", accept="all")
    reg.observe("ha", [cand("ha:device:n1", "Oficina Tomi")])
    assert reg.devices["oficina-tomi"]["status"] == "active"


def test_accept_all_empties_the_inbox_but_never_undoes_an_ignore(tmp_path):
    path = tmp_path / "devices.json"
    reg = Registry(path)
    reg.observe("ha", [cand("ha:device:n1", "Oficina Tomi"), cand("ha:device:n2", "Luz Paula")])
    reg.update("luz-paula", {"status": "ignored"})
    reg = Registry(path, accept="all")
    reg.observe("ha", [], complete=False)
    assert reg.devices["oficina-tomi"]["status"] == "active"
    assert reg.devices["luz-paula"]["status"] == "ignored"


def test_an_unknown_accept_value_is_refused(tmp_path):
    with pytest.raises(ValueError):
        Registry(tmp_path / "devices.json", accept="some")


def test_a_device_can_carry_its_own_icon(tmp_path):
    from home_devices.registry import Registry, Candidate
    import pytest
    reg = Registry(tmp_path / "devices.json")
    reg.observe("ha", [Candidate(key="ha:device:w1", backend="ha", name="Lavadora", kind="binary_sensor")])
    reg.update("lavadora", {"icon": "🧺"})
    assert reg.devices["lavadora"]["icon"] == "🧺"
    with pytest.raises(ValueError):
        reg.update("lavadora", {"icon": "<b>x</b>"})
    reg.update("lavadora", {"icon": ""})
    assert reg.devices["lavadora"]["icon"] == ""
