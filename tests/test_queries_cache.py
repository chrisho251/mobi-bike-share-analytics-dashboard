"""Tests for the dashboard's query cache."""

from mobi import queries


def test_cache_renews_once_per_cycle_after_the_pipeline_run(monkeypatch):
    calls = []

    @queries.ttl_cache(seconds=600, phase=90)
    def read():
        calls.append(1)
        return len(calls)

    clock = {"now": 1_800_000_000 + 89}  # a multiple of 600, plus 89 s
    monkeypatch.setattr(queries.time, "time", lambda: clock["now"])
    first = read()
    clock["now"] += 1  # 90 s past the start of the run: a new cycle
    second = read()
    clock["now"] += 599  # still the same cycle
    assert (first, second, read()) == (1, 2, 2)
