import time

import pytest


class Clock:
    """A clock that moves only when the test advances it."""

    def __init__(self) -> None:
        self.now = 1000.0

    def read(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """Give the test the clock every timer reads its durations on."""
    manual = Clock()
    monkeypatch.setattr(time, "perf_counter", manual.read)
    return manual
