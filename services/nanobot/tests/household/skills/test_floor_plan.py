"""The floor-plan skill: the plan is data and everything drawn comes from it.

An invented flat: a kitchen and a living room side by side, a corridor under
both, a terrace on the right.
"""
import importlib.util
import json
import re
from pathlib import Path

import pytest

DIR = Path(__file__).resolve().parents[3] / "nanobot" / "household" / "skills_data" / "floor-plan"
_spec = importlib.util.spec_from_file_location("floor_plan_under_test", DIR / "plan.py")
P = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(P)

FLAT = {"name": "Depto", "date": "2026-01-02", "rooms": [
    {"name": "Cocina", "poly": [[0, 2], [4, 2], [4, 5], [0, 5]]},
    {"name": "Living", "poly": [[4, 2], [10, 2], [10, 5], [4, 5]]},
    {"name": "Pasillo", "poly": [[0, 0], [10, 0], [10, 2], [0, 2]]},
    {"name": "Terraza", "poly": [[10, 2], [12, 2], [12, 5], [10, 5]]}],
    "doors": [{"x1": 1, "y1": 2, "x2": 1.8, "y2": 2}]}


def flat():
    return P.check_plan(FLAT)


def areas(plan):
    return {r["name"]: r["area"] for r in P.measures(plan)}


class FakeStore(P.Store):
    """The same bookkeeping over a dict; the PDF is somebody else's test."""

    def __init__(self):
        self.files = {}
        self.local = Path("/nowhere")
        self.doc = type("Doc", (), {"_html_to_pdf": staticmethod(lambda a, b: (False, "no browser here"))})

    def names(self):
        return sorted(n for n in self.files if n.endswith(".plan.json"))

    def read(self, name):
        return json.loads(self.files[name])

    def save(self, name, data):
        self.files[name] = data
        return f"download:tomi/alfred/plans/{name}"


def test_the_same_data_gives_the_same_bytes():
    a, b = flat(), P.check_plan(json.loads(json.dumps(flat())))
    assert P.page_html(a)[0] == P.page_html(b)[0]
    assert P.obj_file(a) == P.obj_file(b)
    assert P.step_file(a) == P.step_file(b)


def test_moving_a_wall_changes_its_two_rooms_and_nothing_else():
    before = flat()
    after = P.apply_changes(before, [{"move_wall": {"between": ["Cocina", "Living"], "by": 0.5, "towards": "Living"}}])
    assert areas(after) == {**areas(before), "Cocina": 13.5, "Living": 16.5}
    assert before == flat()                                      # the version before is untouched
    back = P.apply_changes(after, [{"move_wall": {"between": ["Cocina", "Living"], "by": 0.5, "towards": "Cocina"}}])
    assert back["rooms"] == before["rooms"]


def test_moving_part_of_a_long_wall_leaves_a_step():
    # The corridor's long side is shared with two rooms: only one stretch moves.
    after = P.apply_changes(flat(), [{"move_wall": {"between": ["Pasillo", "Cocina"], "by": 0.5, "towards": "Pasillo"}}])
    assert areas(after)["Cocina"] == 14.0 and areas(after)["Pasillo"] == 18.0 and areas(after)["Living"] == 18.0
    corridor = P.find(after, "rooms", "Pasillo")["poly"]
    assert [4.0, 1.5] in corridor and [4.0, 2.0] in corridor
    assert after["doors"][0]["y1"] == 1.5                        # the door goes with its wall


def test_an_impossible_change_saves_nothing_and_says_which():
    store = FakeStore()
    P.run({"data": FLAT}, store)
    with pytest.raises(P.PlanError, match="change 2.*Nothing was saved"):
        P.run({"open": "Depto", "changes": [{"set": {"height": 2.6}},
                                            {"move_wall": {"between": ["Cocina", "Living"], "by": 7, "towards": "Living"}}]}, store)
    assert store.names() == ["depto-v1.plan.json"]


def test_a_door_is_placed_by_the_rooms_it_joins():
    after = P.apply_changes(flat(), [{"add": "doors", "item": {"between": ["Cocina", "Living"], "width": 0.9, "at": 1}}])
    door = after["doors"][-1]
    assert (door["x1"], door["y1"], door["x2"], door["y2"]) == (4.0, 3.0, 4.0, 3.9) and door["new"]
    with pytest.raises(P.PlanError, match="does not fit"):
        P.apply_changes(flat(), [{"add": "doors", "item": {"between": ["Cocina", "Living"], "width": 4}}])
    with pytest.raises(P.PlanError, match="share no wall"):
        P.apply_changes(flat(), [{"add": "doors", "item": {"between": ["Cocina", "Terraza"]}}])


def test_outside_is_also_where_the_terrace_is():
    walls = P.shared_walls(flat(), "Living", "outside")
    assert [round(P.dist(*w), 2) for w in walls] == [6.0, 3.0]
    built = P.build(flat())
    assert {w["t"] for w in built["walls"] if w["outer"]} == {0.15}
    assert built["yard"] and not any(w["a"][0] > 10.01 for w in built["walls"])


def test_a_partition_stays_a_partition_when_only_its_room_is_shown():
    plan = flat()
    keep = {P.find(plan, "rooms", "Cocina")["id"]}
    shared = [w for w in P.build(plan, keep)["walls"] if w["a"][0] == w["b"][0] == 4]
    assert shared and all(w["t"] == 0.10 for w in shared)


def test_the_sheet_is_to_scale():
    page, sheet, scale = P.page_html(flat(), "A4", 100)
    assert (sheet, scale) == ("A4", 100) and "@page{size:297mm 210mm" in page
    # 12 m at 1:100 is 120 mm between the ends of the overall dimension.
    spans = [abs(float(b) - float(a)) for a, b in re.findall(r"M([\d.]+) [\d.]+H([\d.]+)M", page)]
    assert any(abs(s - 120) < 0.02 for s in spans)
    with pytest.raises(P.PlanError, match="does not fit"):
        P.page_html(flat(), "A4", 20)


def test_the_dimensions_along_a_side_add_up():
    for side, whole in (("top", 12.0), ("left", 5.0)):
        marks = P.chain(flat(), side)
        assert abs(marks[-1] - marks[0] - whole) < 1e-9


def test_a_demolished_wall_is_dashed_on_paper_and_gone_from_the_model():
    after = P.apply_changes(flat(), [{"add": "demolish", "item": {"between": ["Cocina", "Living"]}}])
    assert "stroke-dasharray" in P.page_html(after)[0]
    solid = sum(P.area(p) * (hi - lo) for n, c, p, lo, hi in P.solids(after) if c == "wall")
    whole = sum(P.area(p) * (hi - lo) for n, c, p, lo, hi in P.solids(flat()) if c == "wall")
    assert 0.5 < whole - solid < 0.8                             # 3 m x 0.10 x 2.40


def test_what_does_not_fit_is_said():
    after = P.apply_changes(flat(), [
        {"add": "windows", "item": {"between": ["Pasillo", "Cocina"], "width": 1.2, "at": 0.8}},
        {"add": "furniture", "item": {"name": "Mesa", "x": 4, "y": 3, "w": 1, "d": 1}},
        {"add": "doors", "item": {"between": ["Pasillo", "Living"], "width": 0.6}}])
    said = " / ".join(P.checks(after, P.build(after)))
    assert "same stretch of wall" in said and "Mesa runs into a wall" in said and "60 cm wide" in said
    assert P.checks(flat(), P.build(flat())) == []


def test_step_is_closed_references_and_one_solid_per_part():
    text = P.step_file(flat())
    ids = {int(n) for n in re.findall(r"^#(\d+)=", text, re.M)}
    assert {int(n) for n in re.findall(r"#(\d+)", text)} == ids
    assert text.count("MANIFOLD_SOLID_BREP") == len(P.solids(flat()))


def test_versions_follow_each_other_and_keep_their_data():
    store = FakeStore()
    first = P.run({"data": FLAT, "lang": "es"}, store)
    second = P.run({"open": "depto-v1.plan.json", "what": "Cocina más grande", "model": True, "lang": "es", "changes": [
        {"move_wall": {"between": ["Cocina", "Living"], "by": 0.5, "towards": "Living"}}]}, store)
    assert (first["version"], second["version"]) == (1, 2)
    assert "(was 12.00)" in second["rooms"]["Cocina (r1)"]
    assert [ln.split("]")[0][1:] for ln in second["links"]] == ["depto-v2.html", "depto-v2.obj", "depto-v2.step", "depto-v2.plan.json"]
    again = P.run({"open": "Depto", "version": 1}, store)
    assert again["version"] == 1 and store.names() == ["depto-v1.plan.json", "depto-v2.plan.json"]
    third = P.run({"open": "Depto", "changes": [{"set": {"height": 2.6}}]}, store)
    assert third["version"] == 3


def test_the_house_plan_is_asked_for_and_never_guessed(monkeypatch):
    monkeypatch.delenv("HOME_DEVICES_URL", raising=False)
    with pytest.raises(P.PlanError, match="not available here"):
        P.run({"from": "house"}, FakeStore())


@pytest.mark.parametrize("bad", [{}, {"rooms": []}, {"rooms": [{"name": "A", "poly": [[0, 0], [1, 1]]}]},
                                 {"rooms": [{"name": "A", "poly": [[0, 0], [2, 2], [2, 0], [0, 2]]}]},
                                 {"rooms": [{"name": "A", "poly": [[0, 0], [float("nan"), 0], [1, 1]]}]}])
def test_nonsense_is_refused(bad):
    with pytest.raises(P.PlanError):
        P.check_plan(bad)


def test_markup_in_a_name_is_text():
    page = P.page_html(P.check_plan({**FLAT, "name": "<script>x</script>"}))[0]
    assert "<script" not in page


def test_a_project_keeps_its_plans_in_its_own_folder():
    assert P.clean_folder(None) == "alfred/plans"
    assert P.clean_folder("tomi/alfred/projects/cabana/") == "alfred/projects/cabana"
    assert P.clean_folder("alfred/projects/cabana") == "alfred/projects/cabana"
    for bad in ("alfred", "tomi/notes", "alfred/../secrets", "../x", "a/b/alfred/c", "alfred/.hidden"):
        with pytest.raises(P.PlanError):
            P.clean_folder(bad)
