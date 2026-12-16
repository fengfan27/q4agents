"""离线复核纽约到上海的会议时间。只生成邀请草稿，不连接日历。"""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

ny = ZoneInfo("America/New_York")
sh = ZoneInfo("Asia/Shanghai")


def candidates(local):
    instants = set()
    for fold in (0, 1):
        utc = local.replace(tzinfo=ny, fold=fold).astimezone(UTC)
        if utc.astimezone(ny).replace(tzinfo=None) == local:
            instants.add(utc)
    return sorted(instants)


def draft_start(local, confirmed_offset=None):
    options = candidates(local)
    if confirmed_offset is not None:
        options = [
            utc for utc in options
            if utc.astimezone(ny).utcoffset() == confirmed_offset
        ]
    return options[0] if len(options) == 1 else None


def main():
    local = datetime(2025, 11, 2, 1, 30)
    options = candidates(local)
    assert options == [
        datetime(2025, 11, 2, 5, 30, tzinfo=UTC),
        datetime(2025, 11, 2, 6, 30, tzinfo=UTC),
    ]
    assert [utc.astimezone(sh).isoformat() for utc in options] == [
        "2025-11-02T13:30:00+08:00",
        "2025-11-02T14:30:00+08:00",
    ]
    assert draft_start(local) is None
    assert draft_start(local, timedelta(hours=-6)) is None
    assert draft_start(local, timedelta(hours=-4)) == options[0]
    confirmed = draft_start(local, timedelta(hours=-5))
    assert confirmed == options[1]
    assert draft_start(datetime(2025, 11, 2, 2, 30)) == datetime(
        2025, 11, 2, 7, 30, tzinfo=UTC
    )
    assert draft_start(datetime(2025, 3, 9, 2, 30)) is None

    for utc in options:
        print(f"纽约 {utc.astimezone(ny):%Y-%m-%d %H:%M %:z} → "
              f"{utc:%H:%M} UTC → 上海 {utc.astimezone(sh):%H:%M}")
    print(f"未确认时暂停排程，确认第二次后仅生成上海 {confirmed.astimezone(sh):%H:%M} 的邀请草稿。")


if __name__ == "__main__":
    main()
