from __future__ import annotations

#: Upper bounds of the latency buckets, in milliseconds. The last bucket holds everything slower.
#: Buckets, unlike percentiles, can be summed across reports and processes by the dashboard.
#: Keep in sync with the dashboard and the npm SDK.
LATENCY_BUCKETS_MS: tuple[int, ...] = (50, 100, 250, 500, 1000, 2000, 3000, 5000, 10000)


def empty_buckets() -> list[int]:
    return [0] * (len(LATENCY_BUCKETS_MS) + 1)


def bucket_index(ms: float) -> int:
    for index, bound in enumerate(LATENCY_BUCKETS_MS):
        if ms <= bound:
            return index

    return len(LATENCY_BUCKETS_MS)
