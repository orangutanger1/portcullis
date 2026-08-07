import datetime as dt

import pytest

from portcullis.config import DEFAULT_RULES, Paths, Store, write_json

MONDAY = dt.date(2026, 8, 3)


def moment(hhmm: str) -> dt.datetime:
    hour, minute = (int(x) for x in hhmm.split(":"))
    return dt.datetime.combine(MONDAY, dt.time(hour, minute))


class Clock:
    """A settable clock, so schedule-dependent behaviour is deterministic."""

    def __init__(self, hhmm: str = "10:00") -> None:
        self.now = moment(hhmm)

    def set(self, hhmm: str) -> None:
        self.now = moment(hhmm)

    def __call__(self) -> dt.datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path) -> Store:
    paths = Paths(tmp_path).ensure()
    write_json(paths.rules, DEFAULT_RULES)
    write_json(paths.library, {"videos": [], "playlists": [], "channels": []})
    return Store(paths)
