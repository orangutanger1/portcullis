"""The 24-hour library delay.

Curation happens in the evening, when judgement is worst. Nothing added tonight
should be watchable tomorrow morning, or the allowlist just moves the impulse
a few hours earlier.
"""

import datetime as dt
import json

import pytest
from conftest import MATURED
from mitmproxy.test import taddons, tflow, tutils

from portcullis import librarian, youtube_api
from portcullis.addon import Portcullis
from portcullis.config import DEFAULT_RULES, write_json
from portcullis.rules import Library

VIDEO = "dQw4w9WgXcQ"
MEMBER = "aBcDeFgHiJk"
LATER = "bCdEfGhIjKl"
PLAYLIST = "PLZHQObOWTQDPD3MizzM2xVFitgF8hE_ab"

#: Monday 23:30 + 10.5h is Tuesday 10:00 — inside focus hours, but the entry
#: added last night has not yet come of age.
TOO_SOON = 10.5


def watch(store, clock, video_id=VIDEO):
    return store.ruleset().decide_parts(
        "www.youtube.com", "/watch", f"v={video_id}", clock()
    )


@pytest.fixture
def curated_tonight(store, clock):
    clock.set("23:30")
    librarian.add_video(store, VIDEO, "Lecture", "Prof", clock=clock)
    return store


class TestTheDelay:
    def test_tonights_addition_will_not_play_tomorrow_morning(self, curated_tonight, clock):
        clock.advance(TOO_SOON)
        assert curated_tonight.ruleset().is_focus(clock()), "must be inside focus hours"
        assert watch(curated_tonight, clock).action == "block"

    def test_it_plays_once_the_delay_has_passed(self, curated_tonight, clock):
        clock.advance(MATURED)
        assert watch(curated_tonight, clock).action == "allow"

    def test_the_refusal_says_when_it_unlocks(self, curated_tonight, clock):
        clock.advance(TOO_SOON)
        reason = watch(curated_tonight, clock).reason
        assert "recently" in reason and "unlocks in 13h" in reason

    def test_it_is_distinguishable_from_never_having_been_added(self, curated_tonight, clock):
        clock.advance(TOO_SOON)
        assert "not in your library" in watch(curated_tonight, clock, LATER).reason.lower()
        assert "recently" in watch(curated_tonight, clock, VIDEO).reason

    def test_a_maturing_entry_does_not_trigger_a_channel_lookup(self, curated_tonight, clock):
        """We already know what it is; there is nothing to verify."""
        clock.advance(TOO_SOON)
        assert not watch(curated_tonight, clock).verify_channel

    def test_off_hours_are_unaffected(self, curated_tonight, clock):
        clock.advance(0.5)  # still Monday night, gate up
        assert watch(curated_tonight, clock).action == "allow"


class TestTheClockCannotBeRestarted:
    def test_re_adding_does_not_extend_the_wait(self, curated_tonight, clock):
        clock.advance(23.5)  # Tuesday 23:00, gate back up
        librarian.add_video(curated_tonight, VIDEO, "Lecture", clock=clock)
        clock.advance(7)  # Wednesday 06:00, mature under the original stamp
        assert watch(curated_tonight, clock).action == "allow"

    def test_re_adding_does_not_shorten_it_either(self, store, clock):
        clock.set("23:30")
        first = librarian.add_video(store, VIDEO, clock=clock)
        clock.advance(0.25)
        again = librarian.add_video(store, VIDEO, clock=clock)
        assert again["unlocks_at"] == first["unlocks_at"]

    def test_removing_and_re_adding_starts_a_fresh_wait(self, curated_tonight, clock):
        clock.advance(23.5)  # Tuesday 23:00, half an hour short of maturity
        librarian.remove_video(curated_tonight, VIDEO, clock=clock)
        librarian.add_video(curated_tonight, VIDEO, clock=clock)
        clock.advance(7)  # Wednesday 06:00, mature under the old stamp only
        assert watch(curated_tonight, clock).action == "block"

    def test_shortening_the_rule_does_not_release_pending_entries(self, curated_tonight, clock):
        """The unlock time is captured at add time, not recomputed."""
        write_json(
            curated_tonight.paths.rules, dict(DEFAULT_RULES, library_delay_hours=0)
        )
        clock.advance(TOO_SOON)
        assert watch(curated_tonight, clock).action == "block"


class TestConfiguration:
    def test_the_delay_is_configurable(self, store, clock):
        write_json(store.paths.rules, dict(DEFAULT_RULES, library_delay_hours=1))
        clock.set("23:30")
        librarian.add_video(store, VIDEO, clock=clock)
        clock.advance(TOO_SOON)
        assert watch(store, clock).action == "allow"

    def test_zero_disables_it(self, store, clock):
        write_json(store.paths.rules, dict(DEFAULT_RULES, library_delay_hours=0))
        clock.set("23:30")
        librarian.add_video(store, VIDEO, clock=clock)
        clock.advance(TOO_SOON)
        assert watch(store, clock).action == "allow"

    def test_a_nonsense_delay_falls_back_to_the_default(self, store):
        write_json(store.paths.rules, dict(DEFAULT_RULES, library_delay_hours="soon"))
        assert librarian.library_delay(store) == dt.timedelta(
            hours=librarian.DEFAULT_LIBRARY_DELAY_HOURS
        )

    def test_entries_with_no_stamp_are_treated_as_mature(self):
        """Covers hand-written files and anything added before this rule existed."""
        library = Library.parse({"videos": [VIDEO]})
        assert library.allows_video(VIDEO, dt.datetime(2020, 1, 1))


class TestPlaylistsAndChannels:
    @pytest.fixture
    def stub(self, monkeypatch):
        monkeypatch.setattr(youtube_api, "fetch_playlist_videos", lambda pid: [MEMBER])

    def test_playlist_members_wait_too(self, store, clock, stub):
        clock.set("23:30")
        librarian.add_collection(store, "playlists", PLAYLIST, clock=clock)
        clock.advance(TOO_SOON)
        assert watch(store, clock, MEMBER).action == "block"
        clock.advance(MATURED - TOO_SOON)
        assert watch(store, clock, MEMBER).action == "allow"

    def test_the_playlist_page_waits_too(self, store, clock, stub):
        clock.set("23:30")
        librarian.add_collection(store, "playlists", PLAYLIST, clock=clock)
        clock.advance(TOO_SOON)
        decision = store.ruleset().decide_parts(
            "www.youtube.com", "/playlist", f"list={PLAYLIST}", clock()
        )
        assert decision.action == "block" and "recently" in decision.reason

    def test_channels_wait_too(self, store, clock):
        clock.set("23:30")
        librarian.add_collection(store, "channels", "@veritasium", clock=clock)
        clock.advance(TOO_SOON)
        decision = store.ruleset().decide_parts(
            "www.youtube.com", "/@veritasium", "", clock()
        )
        assert decision.action == "block" and "recently" in decision.reason
        clock.advance(MATURED - TOO_SOON)
        assert store.ruleset().decide_parts(
            "www.youtube.com", "/@veritasium", "", clock()
        ).action == "allow"

    def test_refreshing_starts_a_wait_only_for_new_lectures(self, store, clock, monkeypatch):
        """Otherwise Refresh would be a way to add instantly playable content."""
        clock.set("23:30")
        monkeypatch.setattr(youtube_api, "fetch_playlist_videos", lambda pid: [MEMBER])
        librarian.add_collection(store, "playlists", PLAYLIST, clock=clock)
        clock.advance(MATURED)
        assert watch(store, clock, MEMBER).action == "allow"

        clock.set("23:30")  # Wednesday evening
        monkeypatch.setattr(youtube_api, "fetch_playlist_videos", lambda pid: [MEMBER, LATER])
        librarian.refresh_playlists(store, clock)
        clock.advance(TOO_SOON)
        assert watch(store, clock, MEMBER).action == "allow", "already served its time"
        assert watch(store, clock, LATER).action == "block", "new lecture starts fresh"


class TestPlayerGate:
    """The SPA path must honour maturation too, or the rule is cosmetic."""

    def _player(self, addon, video_id):
        request = tutils.treq(
            host="www.youtube.com", port=443, scheme=b"https", method=b"POST",
            path=b"/youtubei/v1/player",
            content=json.dumps({"videoId": video_id, "context": {}}).encode(),
        )
        flow = tflow.tflow(req=request)
        flow.request.headers["host"] = "www.youtube.com"
        flow.request.headers["accept"] = "application/json"
        addon.request(flow)
        return flow

    def test_refuses_a_maturing_video(self, curated_tonight, clock):
        clock.advance(TOO_SOON)
        with taddons.context():
            flow = self._player(Portcullis(curated_tonight, clock), VIDEO)
            payload = json.loads(flow.response.content)
            assert payload["playabilityStatus"]["status"] == "ERROR"
            assert "Unlocks" in payload["playabilityStatus"]["reason"]

    def test_allows_it_once_matured(self, curated_tonight, clock):
        clock.advance(MATURED)
        with taddons.context():
            assert self._player(Portcullis(curated_tonight, clock), VIDEO).response is None


class TestReporting:
    def test_state_marks_pending_entries_with_a_countdown(self, curated_tonight, clock):
        clock.advance(TOO_SOON)
        entry = librarian.state(curated_tonight, clock)["videos"][0]
        assert entry["pending"] is True
        assert 13 * 3600 <= entry["unlocks_in"] <= 14 * 3600

    def test_state_stops_marking_them_once_mature(self, curated_tonight, clock):
        clock.advance(MATURED)
        entry = librarian.state(curated_tonight, clock)["videos"][0]
        assert entry["pending"] is False and entry["unlocks_in"] == 0

    def test_state_reports_the_configured_delay(self, store, clock):
        assert librarian.state(store, clock)["delay_hours"] == 24
