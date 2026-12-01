from types import SimpleNamespace

from upbot_discord.collectors.runtime import PRESENCE_SAMPLE, count_presences


def members(online: int, offline: int) -> list:
    return [SimpleNamespace(raw_status="online")] * online + [SimpleNamespace(raw_status="offline")] * offline


def test_presences_are_counted_exactly_on_small_bots():
    lists = [members(30, 70), members(5, 0)]

    assert count_presences(lists, 105) == 35


def test_presences_are_sampled_on_big_bots():
    total = PRESENCE_SAMPLE * 10
    lists = [members(total // 4, total - total // 4)]
    reads = 0

    class Counting(list):
        def __getitem__(self, index):
            nonlocal reads
            result = super().__getitem__(index)
            reads += len(result) if isinstance(index, slice) else 1
            return result

    estimate = count_presences([Counting(lists[0])], total)

    assert reads <= PRESENCE_SAMPLE
    assert abs(estimate - total // 4) <= total * 0.01
