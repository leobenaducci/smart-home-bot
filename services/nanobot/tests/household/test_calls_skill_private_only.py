"""The phone-calls skill answers in the Private chat only (2026-12-24).

Everyday Alfred is not given it and is told to send the person to Private;
reaching its API by another road outside a private turn is refused.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from nanobot.agent.skills import SkillsLoader
from nanobot.household import private
from nanobot.household.skill_roots import HOUSEHOLD_SKILLS_DIR


@pytest.fixture
def noted(tmp_path):
    private.note_private_only(SkillsLoader(tmp_path, builtin_skills_dir=HOUSEHOLD_SKILLS_DIR))
    yield
    private.note_private_only(SkillsLoader(tmp_path, builtin_skills_dir=Path(tmp_path / "none")))


def test_the_calls_skill_is_private_only(noted):
    assert "calls" in private.hidden_skills()
    assert "calls" in private.private_only_notice(sorted(private.hidden_skills()))


def test_everyday_alfred_is_sent_to_private(noted):
    said = private.private_only_refusal("calls")
    assert said and "Private" in said


def test_its_api_by_another_road_is_refused_outside_private(noted):
    assert private.private_data_refusal("curl -sk https://hub.home:21001/chat/calls/search?q=turno")


def test_a_private_turn_has_it(noted):
    token = private.PRIVATE_TURN.set(True)
    try:
        assert "calls" not in private.hidden_skills()
        assert private.private_only_refusal("calls") is None
        assert private.private_data_refusal("/chat/calls/search") is None
    finally:
        private.PRIVATE_TURN.reset(token)
