from unittest.mock import AsyncMock

import pytest

from morrow.dream import reconsider
from morrow.store import Store


@pytest.mark.parametrize(
    "votes,adopted", [(["B", "A"], True), (["B", "B"], False), (["tie", "A"], False)]
)
async def test_adopt_only_if_blind_comparisons_agree(tmp_path, votes, adopted):
    store = Store(tmp_path)
    sample = dict(
        at="day", event="poll_failed", error="TimeoutError", frames=[["worker.py", 8, "run"]]
    )
    ask = AsyncMock(side_effect=["check network", "baseline", "candidate", *votes])
    await reconsider(store, sample, ask)
    assert ("check network" in store.value("dream:lessons", "[]")) is adopted
    assert store.value("dream:last") == "day"
    assert ask.await_args_list[-1].args[1]["A"] == "candidate"
    store.close()
