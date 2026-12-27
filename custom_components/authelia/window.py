"""Zeitfenster über Prometheus-Zähler.

Nach einem Neustart von Authelia beginnen die Zähler bei 0. Der Tracker addiert dann den letzten
Wert. Deshalb bleiben die Werte eines Zeitfensters richtig.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .metrics import Histogram


@dataclass(slots=True)
class CounterWindow:
    max_age: float
    _points: deque[tuple[float, float]] = field(default_factory=deque)
    _offset: float = 0.0
    _last_raw: float | None = None
    resets: int = 0

    def add(self, timestamp: float, raw_value: float) -> None:
        if self._last_raw is not None and raw_value < self._last_raw:
            # Authelia hat neu gestartet.
            self._offset += self._last_raw
            self.resets += 1
        self._last_raw = raw_value
        self._points.append((timestamp, self._offset + raw_value))
        self._prune(timestamp)

    def _prune(self, now: float) -> None:
        # Der Tracker behält einen Punkt, der älter als max_age ist. Er ist die Basis für das
        # volle Fenster.
        while len(self._points) >= 2 and self._points[1][0] <= now - self.max_age:
            self._points.popleft()

    def delta(self, window: float, now: float) -> float | None:
        """Liefert die Zunahme in den letzten ``window`` Sekunden.

        None: Es gibt weniger als zwei Messpunkte.
        Wenn die Daten für das Fenster nicht reichen, gilt der älteste Punkt.
        """
        if len(self._points) < 2:
            return None
        latest = self._points[-1][1]
        base = self._points[0][1]
        cutoff = now - window
        for ts, value in self._points:
            if ts <= cutoff:
                base = value
            else:
                break
        return max(latest - base, 0.0)

    @property
    def covered_seconds(self) -> float:
        if len(self._points) < 2:
            return 0.0
        return self._points[-1][0] - self._points[0][0]


class HistogramWindow:
    """Histogramme für ein Zeitfenster. Ein Reset löscht die alten Daten."""

    def __init__(self, max_age: float) -> None:
        self.max_age = max_age
        self._points: deque[tuple[float, Histogram]] = deque()

    def add(self, timestamp: float, hist: Histogram) -> None:
        if self._points and hist.count < self._points[-1][1].count:
            self._points.clear()
        self._points.append((timestamp, hist))
        while len(self._points) >= 2 and self._points[1][0] <= timestamp - self.max_age:
            self._points.popleft()

    def over(self, window: float, now: float) -> Histogram | None:
        if len(self._points) < 2:
            return None
        latest = self._points[-1][1]
        base = self._points[0][1]
        for ts, hist in self._points:
            if ts <= now - window:
                base = hist
            else:
                break
        return latest.minus(base)
