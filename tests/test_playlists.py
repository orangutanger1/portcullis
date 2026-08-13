"""Playlist support: expansion, matching, and the paths a real session takes."""

import datetime as dt
import json

import pytest

from conftest import MATURED
from mitmproxy.test import taddons, tflow, tutils

from portcullis import librarian, youtube_api
from portcullis.addon import Portcullis
from portcullis.config import DEFAULT_RULES, write_json
from portcullis.rules import Library, Ruleset, extract_playlist_id

#: Any moment far past every stamp, for entries parsed without one.
NOW = dt.datetime(2030, 1, 1)

VIDEO = "dQw4w9WgXcQ"
MEMBER = "aBcDeFgHiJk"
STRANGER = "zZzZzZzZzZz"
PLAYLIST = "PLZHQObOWTQDPD3MizzM2xVFitgF8hE_ab"


@pytest.fixture
def stub_fetch(monkeypatch):
    calls = []

    def fake(playlist_id):
        calls.append(playlist_id)
        if playlist_id == "PLmissing":
            raise youtube_api.LookupError_("that playlist is empty, private, or does not exist")
        return [MEMBER, "bCdEfGhIjKl"]

    monkeypatch.setattr(youtube_api, "fetch_playlist_videos", fake)
    return calls


class TestPlaylistIdExtraction:
    @pytest.mark.parametrize(
        "value",
        [
            PLAYLIST,
            f"https://www.youtube.com/playlist?list={PLAYLIST}",
            f"https://www.youtube.com/watch?v={VIDEO}&list={PLAYLIST}&index=2",
            f"youtube.com/playlist?list={PLAYLIST}",
        ],
    )
    def test_accepts_ids_and_every_url_shape(self, value):
        assert extract_playlist_id(value) == PLAYLIST

    @pytest.mark.parametrize("value", ["", "https://example.com/", "https://youtube.com/watch?v=x"])
    def test_rejects_input_with_no_playlist(self, value):
        assert extract_playlist_id(value) is None


class TestLibraryExpansion:
    def test_expanded_members_are_playable(self):
        library = Library.parse({"playlists": [PLAYLIST], "playlist_videos": {PLAYLIST: [MEMBER]}})
        assert library.allows_video(MEMBER, NOW)
        assert not library.allows_video(STRANGER, NOW)

    def test_expansion_is_kept_separate_from_directly_added_videos(self):
        library = Library.parse({"videos": [VIDEO], "playlist_videos": {PLAYLIST: [MEMBER]}})
        assert library.videos == frozenset({VIDEO})
        assert library.playlist_videos == frozenset({MEMBER})
        assert library.allows_video(VIDEO, NOW) and library.allows_video(MEMBER, NOW)

    def test_junk_in_the_expansion_is_discarded(self):
        library = Library.parse(
            {"playlist_videos": {PLAYLIST: [MEMBER, "short", 7], "not a playlist!!": ["x" * 11]}}
        )
        assert library.playlist_videos == frozenset({MEMBER})

    def test_a_malformed_expansion_does_not_break_parsing(self):
        assert Library.parse({"playlist_videos": "nonsense"}).playlist_videos == frozenset()


class TestPlaylistDecisions:
    def ruleset(self, **library):
        return Ruleset.parse(DEFAULT_RULES, library)

    def when(self):
        return dt.datetime(2026, 8, 3, 10, 0)

    def test_member_plays_even_without_the_list_parameter(self):
        """Autoplay drops `list=`; matching on ids is what keeps a course working."""
        ruleset = self.ruleset(playlists=[PLAYLIST], playlist_videos={PLAYLIST: [MEMBER]})
        assert ruleset.decide_parts(
            "www.youtube.com", "/watch", f"v={MEMBER}", self.when()
        ).action == "allow"

    def test_non_member_is_still_refused(self):
        ruleset = self.ruleset(playlists=[PLAYLIST], playlist_videos={PLAYLIST: [MEMBER]})
        assert ruleset.decide_parts(
            "www.youtube.com", "/watch", f"v={STRANGER}", self.when()
        ).action == "block"

    def test_playlist_page_opens(self):
        ruleset = self.ruleset(playlists=[PLAYLIST], playlist_videos={PLAYLIST: [MEMBER]})
        assert ruleset.decide_parts(
            "www.youtube.com", "/playlist", f"list={PLAYLIST}", self.when()
        ).action == "allow"

    def test_short_link_to_a_member_opens(self):
        ruleset = self.ruleset(playlists=[PLAYLIST], playlist_videos={PLAYLIST: [MEMBER]})
        assert ruleset.decide_parts(
            "youtu.be", f"/{MEMBER}", "", self.when()
        ).action == "allow"


class TestAddingPlaylists:
    def test_resolves_and_stores_the_members(self, store, clock, stub_fetch):
        clock.set("23:30")
        result = librarian.add_collection(store, "playlists", PLAYLIST, clock=clock)
        assert result["videos"] == 2
        assert store.ruleset().library.knows_video(MEMBER)
        assert not store.ruleset().library.allows_video(MEMBER, clock()), "still maturing"
        clock.advance(MATURED)
        assert store.ruleset().library.allows_video(MEMBER, clock())

    def test_accepts_a_playlist_url(self, store, clock, stub_fetch):
        clock.set("23:30")
        librarian.add_collection(
            store, "playlists", f"https://www.youtube.com/playlist?list={PLAYLIST}", clock=clock
        )
        assert PLAYLIST in store.ruleset().library.playlists

    def test_an_unreadable_playlist_is_refused_rather_than_stored_empty(self, store, clock, stub_fetch):
        clock.set("23:30")
        with pytest.raises(librarian.Refused):
            librarian.add_collection(store, "playlists", "PLmissing", clock=clock)
        assert store.ruleset().library.playlists == frozenset()

    def test_is_accepted_during_focus_but_does_not_play_today(self, store, clock, stub_fetch):
        clock.set("10:00")
        librarian.add_collection(store, "playlists", PLAYLIST, clock=clock)
        library = store.ruleset().library
        assert PLAYLIST in library.playlists
        assert not library.allows_playlist(PLAYLIST, clock())

    def test_removal_drops_the_expansion_too(self, store, clock, stub_fetch):
        clock.set("23:30")
        librarian.add_collection(store, "playlists", PLAYLIST, clock=clock)
        librarian.remove_collection(store, "playlists", PLAYLIST, clock=clock)
        library = store.ruleset().library
        assert library.playlists == frozenset() and library.playlist_videos == frozenset()

    def test_state_reports_the_resolved_count(self, store, clock, stub_fetch):
        clock.set("23:30")
        librarian.add_collection(store, "playlists", PLAYLIST, clock=clock)
        state = librarian.state(store, clock)
        assert state["playlists"][0]["id"] == PLAYLIST
        assert state["playlists"][0]["videos"] == 2
        assert state["playlist_videos"] == 2


class TestRefresh:
    def test_picks_up_new_lectures(self, store, clock, monkeypatch):
        clock.set("23:30")
        monkeypatch.setattr(youtube_api, "fetch_playlist_videos", lambda pid: [MEMBER])
        librarian.add_collection(store, "playlists", PLAYLIST, clock=clock)
        monkeypatch.setattr(youtube_api, "fetch_playlist_videos", lambda pid: [MEMBER, STRANGER])
        librarian.refresh_playlists(store, clock)
        clock.advance(MATURED)
        assert store.ruleset().library.allows_video(STRANGER, clock())

    def test_new_lectures_found_during_focus_still_wait(self, store, clock, monkeypatch):
        clock.set("10:00")
        monkeypatch.setattr(youtube_api, "fetch_playlist_videos", lambda pid: [MEMBER])
        librarian.add_collection(store, "playlists", PLAYLIST, clock=clock)
        clock.advance(24)
        monkeypatch.setattr(youtube_api, "fetch_playlist_videos", lambda pid: [MEMBER, STRANGER])
        librarian.refresh_playlists(store, clock)
        library = store.ruleset().library
        assert library.allows_video(MEMBER, clock()), "existing lecture keeps its stamp"
        assert not library.allows_video(STRANGER, clock()), "new lecture starts its own wait"

    def test_a_failing_playlist_does_not_wipe_the_others(self, store, clock, monkeypatch):
        clock.set("23:30")
        monkeypatch.setattr(youtube_api, "fetch_playlist_videos", lambda pid: [MEMBER])
        librarian.add_collection(store, "playlists", PLAYLIST, clock=clock)

        def broken(pid):
            raise youtube_api.LookupError_("network down")

        monkeypatch.setattr(youtube_api, "fetch_playlist_videos", broken)
        result = librarian.refresh_playlists(store, clock)
        assert "failed" in str(result["playlists"][PLAYLIST])
        assert store.ruleset().library.knows_video(MEMBER), "kept the last good expansion"


class TestPlayerGateWithPlaylists:
    def _player(self, addon, video_id, playlist_id=None):
        body = {"videoId": video_id, "context": {}}
        if playlist_id:
            body["playlistId"] = playlist_id
        request = tutils.treq(
            host="www.youtube.com", port=443, scheme=b"https", method=b"POST",
            path=b"/youtubei/v1/player", content=json.dumps(body).encode(),
        )
        flow = tflow.tflow(req=request)
        flow.request.headers["host"] = "www.youtube.com"
        flow.request.headers["accept"] = "application/json"
        addon.request(flow)
        return flow

    @pytest.fixture
    def curated(self, store, clock, stub_fetch):
        clock.set("23:30")
        librarian.add_collection(store, "playlists", PLAYLIST, clock=clock)
        clock.advance(MATURED)
        return store

    def test_playlist_member_plays(self, curated, clock):
        with taddons.context():
            assert self._player(Portcullis(curated, clock), MEMBER).response is None

    def test_stranger_is_refused(self, curated, clock):
        with taddons.context():
            flow = self._player(Portcullis(curated, clock), STRANGER)
            assert json.loads(flow.response.content)["playabilityStatus"]["status"] == "ERROR"

    def test_playlist_context_in_the_request_body_is_honoured(self, curated, clock):
        """YouTube sends playlistId when playing through a queue."""
        with taddons.context():
            flow = self._player(Portcullis(curated, clock), STRANGER, playlist_id=PLAYLIST)
            assert flow.response is None

    def test_an_unlisted_playlist_context_grants_nothing(self, curated, clock):
        with taddons.context():
            flow = self._player(Portcullis(curated, clock), STRANGER, playlist_id="PLother")
            assert flow.response is not None


class TestChannelPass:
    """A channel-allowlisted video must survive the player call that follows."""

    def _watch(self, addon, video_id):
        request = tutils.treq(
            host="www.youtube.com", port=443, scheme=b"https",
            path=f"/watch?v={video_id}".encode(),
        )
        flow = tflow.tflow(req=request)
        flow.request.headers["host"] = "www.youtube.com"
        flow.request.headers["accept"] = "text/html"
        addon.request(flow)
        return flow

    def test_pass_is_granted_after_the_channel_checks_out(self, store, clock):
        clock.set("23:30")
        librarian.add_collection(store, "channels", "UC_x5XG1OV2P6uZZ5FSM9Ttw", clock=clock)
        clock.advance(MATURED)
        with taddons.context():
            addon = Portcullis(store, clock)
            flow = self._watch(addon, STRANGER)
            flow.response = tutils.tresp(
                content=b'<html><head></head><body>{"microformat":'
                b'{"externalChannelId":"UC_x5XG1OV2P6uZZ5FSM9Ttw"}}</body></html>'
            )
            flow.response.headers["content-type"] = "text/html"
            addon.response(flow)
            assert flow.response.status_code == 200
            assert addon._has_pass(STRANGER)

    def test_no_pass_when_the_channel_does_not_check_out(self, store, clock):
        clock.set("23:30")
        librarian.add_collection(store, "channels", "@someone", clock=clock)
        clock.advance(MATURED)
        with taddons.context():
            addon = Portcullis(store, clock)
            flow = self._watch(addon, STRANGER)
            flow.response = tutils.tresp(content=b"<html><head></head><body>{}</body></html>")
            flow.response.headers["content-type"] = "text/html"
            addon.response(flow)
            assert flow.response.status_code == 403
            assert not addon._has_pass(STRANGER)

    def test_a_pass_expires(self, store, clock, stub_fetch):
        clock.set("23:30")
        librarian.add_collection(store, "playlists", PLAYLIST, clock=clock)
        clock.advance(MATURED)
        with taddons.context():
            addon = Portcullis(store, clock)
            addon._grant_pass(STRANGER)
            assert addon._has_pass(STRANGER)
            clock.now = clock.now + dt.timedelta(hours=7)
            assert not addon._has_pass(STRANGER)


class TestHarvester:
    """Offline coverage of the page-shape parsing, using YouTube's real shapes."""

    def build(self, lockups, token=None, declared=None):
        contents = [{"lockupViewModel": lockup} for lockup in lockups]
        if token:
            contents.append(
                {"continuationItemViewModel": {"continuationCommand": {"token": token}}}
            )
        document = {"contents": contents}
        if declared is not None:
            document["header"] = {
                "stats": [{"runs": [{"text": str(declared)}, {"text": " videos"}]}]
            }
        return document

    def lockup(self, video_id, kind="LOCKUP_CONTENT_TYPE_VIDEO"):
        return {"contentId": video_id, "contentType": kind}

    def test_collects_video_lockups_in_order(self):
        found, seen = [], set()
        youtube_api._harvest(
            self.build([self.lockup(MEMBER), self.lockup(STRANGER)]), found, seen
        )
        assert found == [MEMBER, STRANGER]

    def test_skips_lockups_that_are_not_videos(self):
        found, seen = [], set()
        youtube_api._harvest(
            self.build([self.lockup(MEMBER), self.lockup(STRANGER, "LOCKUP_CONTENT_TYPE_PLAYLIST")]),
            found, seen,
        )
        assert found == [MEMBER]

    def test_supports_the_older_renderer(self):
        found, seen = [], set()
        youtube_api._harvest({"x": {"playlistVideoRenderer": {"videoId": VIDEO}}}, found, seen)
        assert found == [VIDEO]

    def test_returns_the_continuation_token(self):
        found, seen = [], set()
        token = youtube_api._harvest(self.build([self.lockup(MEMBER)], token="TOK"), found, seen)
        assert token == "TOK"

    def test_ignores_tokens_that_are_not_list_continuations(self):
        """A related-playlists shelf must not smuggle its videos into the allowlist."""
        document = {
            "shelf": {"someOtherRenderer": {"continuationCommand": {"token": "SHELF"}}},
            "list": {"lockupViewModel": self.lockup(MEMBER)},
        }
        found, seen = [], set()
        assert youtube_api._harvest(document, found, seen) is None

    def test_deduplicates_across_pages(self):
        found, seen = [], set()
        youtube_api._harvest(self.build([self.lockup(MEMBER)]), found, seen)
        youtube_api._harvest(self.build([self.lockup(MEMBER), self.lockup(STRANGER)]), found, seen)
        assert found == [MEMBER, STRANGER]

    def test_reads_the_declared_count(self):
        assert youtube_api._declared_count(self.build([], declared=241)) == 241
        assert youtube_api._declared_count(self.build([], declared="1,024")) == 1024

    def test_declared_count_is_absent_when_unstated(self):
        assert youtube_api._declared_count(self.build([])) is None
