"""A question whose webhook was lost is still caught when the backfill loop finds it, if it is recent."""
from app.main import reconcile_once
from app.providers.base import ProviderUtterance
from tests.conftest import start_meeting

NOW = 1_797_566_000.0  # seconds


def line(text, age_s):
    return ProviderUtterance("Sam", "8:guest:sam", False, int((NOW - age_s) * 1000), 900, text)


def test_recent_backfilled_question_triggers(client, provider, store):
    mid = start_meeting(client)
    provider.transcript = [line("Can we do that, Inky?", age_s=10)]
    assert reconcile_once(store, provider, client.app.state.wake, now=NOW) == 1
    (req,) = store.requests(mid)
    assert req["question"] == "Can we do that?"


def test_old_backfilled_question_is_ignored(client, provider, store):
    mid = start_meeting(client)
    provider.transcript = [line("Can we do that, Inky?", age_s=120)]   # too late to answer
    assert reconcile_once(store, provider, client.app.state.wake, now=NOW) == 1
    assert store.requests(mid) == []
