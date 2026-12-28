from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from morrow.board import gate
from morrow.config import Settings

TZ = ZoneInfo("UTC")


def ts(hour):
    return datetime(2026, 11, 24, hour, tzinfo=TZ).timestamp()


@pytest.mark.parametrize(
    "hour,paused,last_owner,sends,blocked",
    [
        (8, False, None, [], True),
        (9, False, None, [], False),
        (22, False, None, [], True),
        (15, True, None, [], True),
        (15, False, ts(15) - 10, [], True),
        (15, False, None, [ts(14)], True),
        (11, False, None, [ts(9)], True),
        (12, False, None, [ts(9)], False),
        (19, False, None, [ts(10), ts(14)], False),
        (19, False, None, [ts(15)], False),
    ],
)
def test_origin_gates(hour, paused, last_owner, sends, blocked):
    cfg = Settings(telegram_owner_id=1, telegram_bot_token="fake")
    assert (gate(cfg, ts(hour), paused, last_owner, sends, "autonomous") != ts(hour)) == blocked
    assert gate(cfg, ts(hour), paused, last_owner, sends, "explicit") == ts(hour)


def test_default_daily_budget_defers_sixth_initiative():
    cfg = Settings(
        telegram_owner_id=1,
        telegram_bot_token="fake",
        cooldown_seconds=0,
    )
    sends = [ts(hour) for hour in (9, 10, 11, 12)]
    assert gate(cfg, ts(13), False, None, sends, "autonomous") == ts(13)
    sends.append(ts(13))
    next_morning = datetime(2026, 11, 25, 9, tzinfo=TZ).timestamp()
    assert gate(cfg, ts(14), False, None, sends, "autonomous") == next_morning


def test_five_initiatives_fit_in_default_day():
    cfg = Settings(telegram_owner_id=1, telegram_bot_token="fake")
    sends = []
    for hour in (9, 12, 15, 18, 21):
        assert gate(cfg, ts(hour), False, None, sends, "autonomous") == ts(hour)
        sends.append(ts(hour))
