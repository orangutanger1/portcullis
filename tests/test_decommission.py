"""The only supported exit: filing a request and waiting it out."""

import datetime as dt
import json

import pytest

from portcullis import decommission
from portcullis.config import DEFAULT_RULES, write_json
from portcullis.install import Abort, cmd_uninstall


class Args:
    purge = False


class TestRequesting:
    def test_nothing_is_pending_by_default(self, store, clock):
        state = decommission.status(store, clock)
        assert not state["pending"] and not state["matured"]

    def test_filing_records_a_maturity_time(self, store, clock):
        clock.set("10:00")
        state = decommission.request(store, "too strict", clock)
        assert state["pending"] and not state["matured"]
        assert state["reason"] == "too strict"
        assert state["remaining_seconds"] == pytest.approx(48 * 3600, abs=60)

    def test_filing_twice_does_not_restart_the_clock(self, store, clock):
        clock.set("10:00")
        first = decommission.request(store, clock=clock)
        clock.set("22:00")
        again = decommission.request(store, clock=clock)
        assert again["matures_at"] == first["matures_at"]

    def test_the_gate_keeps_working_while_pending(self, store, clock):
        clock.set("10:00")
        decommission.request(store, clock=clock)
        assert store.ruleset().is_focus(clock())

    def test_cancelling_clears_it(self, store, clock):
        decommission.request(store, clock=clock)
        decommission.cancel(store)
        assert not decommission.status(store, clock)["pending"]


class TestMaturity:
    def _file_and_wait(self, store, clock, hours):
        clock.set("10:00")
        decommission.request(store, clock=clock)
        clock.now = clock.now + dt.timedelta(hours=hours)
        return decommission.status(store, clock)

    def test_is_not_reached_early(self, store, clock):
        assert not self._file_and_wait(store, clock, 47)["matured"]

    def test_is_reached_after_the_delay(self, store, clock):
        assert self._file_and_wait(store, clock, 49)["matured"]

    def test_delay_is_configurable(self, store, clock):
        write_json(store.paths.rules, dict(DEFAULT_RULES, decommission_delay_hours=2))
        clock.set("10:00")
        decommission.request(store, clock=clock)
        clock.now = clock.now + dt.timedelta(hours=3)
        assert decommission.status(store, clock)["matured"]

    def test_the_delay_in_force_is_the_one_captured_at_filing(self, store, clock):
        """Shortening the delay afterwards must not fast-forward a pending request."""
        clock.set("10:00")
        decommission.request(store, clock=clock)
        write_json(store.paths.rules, dict(DEFAULT_RULES, decommission_delay_hours=0))
        clock.now = clock.now + dt.timedelta(hours=1)
        assert not decommission.status(store, clock)["matured"]


class TestRobustness:
    def test_a_corrupt_marker_is_not_an_instant_exit(self, store, clock):
        decommission.marker_path(store).write_text("{ not json", encoding="utf-8")
        assert not decommission.status(store, clock)["matured"]

    def test_a_marker_with_a_bad_timestamp_is_not_an_instant_exit(self, store, clock):
        decommission.marker_path(store).write_text(
            json.dumps({"requested": "whenever"}), encoding="utf-8"
        )
        state = decommission.status(store, clock)
        assert not state["pending"] and not state["matured"]

    def test_a_backdated_marker_still_has_to_be_written_as_admin(self, store, clock):
        """Backdating works, but the file lives in an Administrators-only directory."""
        clock.set("10:00")
        decommission.marker_path(store).write_text(
            json.dumps({"requested": "2020-01-01T00:00:00", "delay_hours": 48}), encoding="utf-8"
        )
        assert decommission.status(store, clock)["matured"]

    def test_a_nonsense_delay_falls_back_to_the_default(self, store):
        write_json(store.paths.rules, dict(DEFAULT_RULES, decommission_delay_hours="soon"))
        assert decommission.delay_hours(store) == decommission.DEFAULT_DELAY_HOURS

    def test_a_negative_delay_is_clamped(self, store):
        write_json(store.paths.rules, dict(DEFAULT_RULES, decommission_delay_hours=-99))
        assert decommission.delay_hours(store) == 0


class TestDescribe:
    def test_reports_nothing_pending(self, store, clock):
        assert decommission.describe(decommission.status(store, clock)) == "none pending"

    def test_reports_remaining_time(self, store, clock):
        clock.set("10:00")
        state = decommission.request(store, clock=clock)
        assert "48h" in decommission.describe(state)

    def test_reports_maturity(self, store, clock):
        clock.set("10:00")
        decommission.request(store, clock=clock)
        clock.now = clock.now + dt.timedelta(hours=50)
        assert "matured" in decommission.describe(decommission.status(store, clock))


class TestUninstallGate:
    """`uninstall` is not a bypass: it refuses until a request has matured."""

    @pytest.fixture(autouse=True)
    def as_admin(self, monkeypatch, store):
        import portcullis.install as install

        monkeypatch.setattr(install, "is_admin", lambda: True)
        monkeypatch.setattr(install, "paths", lambda: store.paths)
        monkeypatch.setattr(install, "stop_task", lambda: None)
        monkeypatch.setattr(install, "clear_hosts", lambda: None)
        monkeypatch.setattr(install, "clear_policies", lambda: None)
        monkeypatch.setattr(install, "untrust_ca", lambda target: None)

    def test_refuses_with_no_request(self, store):
        with pytest.raises(Abort) as exc:
            cmd_uninstall(Args())
        assert "no matured decommission request" in str(exc.value)

    def test_refuses_while_a_request_is_still_pending(self, store):
        # Real clock: cmd_uninstall is production code and reads the wall clock.
        decommission.request(store)
        with pytest.raises(Abort) as exc:
            cmd_uninstall(Args())
        assert "pending" in str(exc.value)

    def test_proceeds_once_matured(self, store):
        decommission.marker_path(store).write_text(
            json.dumps({"requested": "2020-01-01T00:00:00", "delay_hours": 48}), encoding="utf-8"
        )
        assert cmd_uninstall(Args()) == 0
