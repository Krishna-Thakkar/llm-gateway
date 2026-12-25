"""How quickly each model has answered lately."""

import time

from tomato.shared.config import Model


class Latencies:
    """A moving average of the time to first token, kept by each worker for itself."""

    def __init__(self, weight: float, idle_seconds: float) -> None:
        """The weight is the share of the newest value in the average."""
        self._weight = weight
        self._idle_seconds = idle_seconds
        self._averages: dict[str, tuple[float, float]] = {}

    def add(self, name: str, seconds: float) -> None:
        """Take in one measurement."""
        milliseconds = seconds * 1000
        if (average := self._recent(name)) is not None:
            milliseconds = average + self._weight * (milliseconds - average)
        self._averages[name] = (milliseconds, time.monotonic())

    def expected_ms(self, model: Model) -> float:
        """The average, or the catalog's value if there is no recent one."""
        average = self._recent(model.name)
        return model.default_ttft_ms if average is None else average

    def _recent(self, name: str) -> float | None:
        """The average, unless nothing was measured for a while."""
        average, measured_at = self._averages.get(name, (0.0, float("-inf")))
        return average if time.monotonic() - measured_at < self._idle_seconds else None
