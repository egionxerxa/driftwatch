"""Test doubles shared by several test modules."""

import asyncio


class FakeClock:
    """A clock that only moves when the code under test sleeps."""

    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        """Advance time instantly, but still yield so other tasks get to run."""
        self.sleeps.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)
