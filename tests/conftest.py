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
        """Move to a time of day, keeping the current date."""
        hour, minute = (int(x) for x in hhmm.split(":"))
        self.now = self.now.replace(hour=hour, minute=minute, second=0, microsecond=0)

    def advance(self, hours: float) -> None:
        self.now += dt.timedelta(hours=hours)

    def __call__(self) -> dt.datetime:
        return self.now


#: Curate at 23:30, then jump to the next focus period in which the 24-hour
#: library delay has elapsed: Monday 23:30 + 30.5h is Wednesday 06:00.
MATURED = 30.5


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path) -> Store:
    paths = Paths(tmp_path).ensure()
    write_json(paths.rules, DEFAULT_RULES)
    write_json(paths.library, {"videos": [], "playlists": [], "channels": []})
    return Store(paths)
