"""What the phone's widget lists: the person's reminders, not the assistant's
own housekeeping (GET /v1/cron/upcoming)."""
from nanobot.cron.types import CronJob, CronJobState, CronPayload, CronSchedule
from nanobot.household.api_server import upcoming_reminders


def job(id, *, kind="agent_turn", origin="homeweb:999000111:2026-12-12:1", at=None,
        enabled=True, schedule="at", name=None):
    return CronJob(
        id=id, name=name or id, enabled=enabled,
        schedule=CronSchedule(kind=schedule, at_ms=at),
        payload=CronPayload(kind=kind, message=f"Remind Tomi: {id}", origin_chat_id=origin),
        state=CronJobState(next_run_at_ms=at),
    )


def test_only_the_persons_own_reminders_soonest_first():
    jobs = [
        job("dentist", at=3000),
        job("pills", at=1000, schedule="cron"),
        job("dream", kind="system_event", origin=None, at=500, schedule="every"),
        job("backup-watch", origin=None, at=600, schedule="cron"),
        job("off", at=700, enabled=False),
        job("fired", at=None),
    ]
    out = upcoming_reminders(jobs)
    assert [j["id"] for j in out] == ["pills", "dentist"]
    assert out[0]["recurring"] is True and out[1]["recurring"] is False
    assert out[1]["next_run_at_ms"] == 3000


def test_limit_is_kept_within_bounds():
    jobs = [job(f"r{i}", at=1000 + i) for i in range(30)]
    assert len(upcoming_reminders(jobs, 3)) == 3
    assert len(upcoming_reminders(jobs, 0)) == 1
    assert len(upcoming_reminders(jobs, 99)) == 20
