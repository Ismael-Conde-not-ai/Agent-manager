"""In-process metrics: counts and durations, reported by GET /system/stats.

Each measurement has a name and a few labels (route, outcome, model...).
For every name+labels pair the registry keeps the total count and the
durations of the last WINDOW measurements, from which it reports p50, p95
and the maximum. Values live in memory and restart at zero with the
process; nothing is exported.
"""

import math
import threading
import time
from collections import deque
from contextlib import contextmanager
from datetime import UTC, datetime

# Durations kept per name+labels for the percentiles.
WINDOW = 500


def _percentile(sorted_values, fraction):
    """Nearest-rank percentile: the smallest value with at least fraction
    of the values at or below it."""
    if not sorted_values:
        return None
    index = max(0, math.ceil(fraction * len(sorted_values)) - 1)
    return round(sorted_values[index], 1)


class Metrics:
    def __init__(self, window=WINDOW):
        self.window = window
        self._lock = threading.Lock()
        self.reset()

    def reset(self):
        with self._lock:
            self._series = {}
            self.since = datetime.now(UTC).isoformat()

    def observe(self, name, duration_ms, **labels):
        """Count one occurrence of name with labels, taking duration_ms."""
        key = (name, tuple(sorted((k, str(v)) for k, v in labels.items())))
        with self._lock:
            series = self._series.get(key)
            if series is None:
                series = self._series[key] = {
                    "count": 0, "durations": deque(maxlen=self.window),
                }
            series["count"] += 1
            series["durations"].append(float(duration_ms))

    @contextmanager
    def timer(self, name, **labels):
        """Time a block. The block may set labels["outcome"] (or others)
        on the yielded dict; an exception records outcome=error:<Type>
        unless the block set one, then propagates."""
        start = time.perf_counter()
        try:
            yield labels
        except BaseException as error:
            labels.setdefault("outcome", f"error:{type(error).__name__}")
            raise
        finally:
            labels.setdefault("outcome", "ok")
            self.observe(name, (time.perf_counter() - start) * 1000, **labels)

    def snapshot(self):
        """Every series: name, labels, count, and p50/p95/max in ms."""
        with self._lock:
            items = [
                (name, labels, series["count"], sorted(series["durations"]))
                for (name, labels), series in self._series.items()
            ]
            since = self.since
        groups = {}
        for name, labels, count, durations in sorted(items):
            groups.setdefault(name, []).append({
                "labels": dict(labels),
                "count": count,
                "p50_ms": _percentile(durations, 0.5),
                "p95_ms": _percentile(durations, 0.95),
                "max_ms": round(durations[-1], 1) if durations else None,
            })
        return {"since": since, "window": self.window, "metrics": groups}


metrics = Metrics()
