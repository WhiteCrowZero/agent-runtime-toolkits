"""Time intervals shared by trace and resource reports."""

from collections.abc import Iterable


def union_duration(
    intervals: Iterable[tuple[int, int]], window: tuple[int, int],
) -> int:
    """Return the non-overlapping duration within a single clock domain."""
    window_start, window_end = window
    if window_end < window_start:
        raise ValueError("Window must end at or after its start")
    clipped = sorted(
        (max(start, window_start), min(stop, window_end))
        for start, stop in intervals if stop > start and stop > window_start and start < window_end
    )
    covered = 0
    latest = window_start
    for start, stop in clipped:
        if stop > latest:
            covered += stop - max(start, latest)
            latest = stop
    return covered
