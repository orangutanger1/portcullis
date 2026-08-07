import pytest

from conftest import MATURED

from portcullis import librarian
from portcullis.librarian import Refused

VIDEO = "dQw4w9WgXcQ"
OTHER = "aBcDeFgHiJk"


class TestAddingDuringFocus:
    def test_is_refused(self, store, clock):
        clock.set("10:00")
        with pytest.raises(Refused) as exc:
            librarian.add_video(store, VIDEO, clock=clock)
        assert "23:00" in str(exc.value)

    def test_leaves_the_library_untouched(self, store, clock):
        clock.set("10:00")
        with pytest.raises(Refused):
            librarian.add_video(store, VIDEO, clock=clock)
        assert store.ruleset().library.videos == frozenset()

    def test_applies_to_playlists_and_channels_too(self, store, clock):
        clock.set("10:00")
        for kind, value in (("playlists", "PLabc"), ("channels", "@veritasium")):
            with pytest.raises(Refused):
                librarian.add_collection(store, kind, value, clock=clock)


class TestAddingOutsideFocus:
    def test_stores_the_video_and_its_metadata(self, store, clock):
        clock.set("23:30")
        librarian.add_video(store, VIDEO, "Linear algebra", "3Blue1Brown", clock=clock)
        state = librarian.state(store, clock)
        assert [v["id"] for v in state["videos"]] == [VIDEO]
        assert state["videos"][0]["title"] == "Linear algebra"
        assert state["videos"][0]["channel"] == "3Blue1Brown"

    def test_takes_effect_for_the_next_focus_period(self, store, clock):
        clock.set("23:30")
        librarian.add_video(store, VIDEO, clock=clock)
        clock.advance(MATURED)
        assert VIDEO in store.ruleset().library.videos

    def test_is_idempotent(self, store, clock):
        clock.set("23:30")
        librarian.add_video(store, VIDEO, clock=clock)
        librarian.add_video(store, VIDEO, "again", clock=clock)
        assert len(librarian.state(store, clock)["videos"]) == 1

    def test_rejects_things_that_are_not_video_ids(self, store, clock):
        clock.set("23:30")
        with pytest.raises(Refused):
            librarian.add_video(store, "https://youtube.com", clock=clock)

    def test_normalizes_channel_handles(self, store, clock):
        clock.set("23:30")
        librarian.add_collection(store, "channels", "@Veritasium", clock=clock)
        assert store.ruleset().library.knows_channel("veritasium")

    def test_rejects_malformed_channels(self, store, clock):
        clock.set("23:30")
        with pytest.raises(Refused):
            librarian.add_collection(store, "channels", "no spaces here", clock=clock)


class TestRemoval:
    """Shrinking the allowlist can never be a bypass, so it is always allowed."""

    def test_works_during_focus_hours(self, store, clock):
        clock.set("23:30")
        librarian.add_video(store, VIDEO, clock=clock)
        clock.advance(MATURED)
        librarian.remove_video(store, VIDEO, clock=clock)
        assert store.ruleset().library.videos == frozenset()

    def test_drops_the_metadata_too(self, store, clock):
        clock.set("23:30")
        librarian.add_video(store, VIDEO, "title", clock=clock)
        librarian.remove_video(store, VIDEO, clock=clock)
        _, raw = store.raw()
        assert VIDEO not in raw["meta"]

    def test_removing_an_absent_entry_is_harmless(self, store, clock):
        assert librarian.remove_video(store, OTHER, clock=clock)["ok"]


class TestState:
    def test_reports_the_gate(self, store, clock):
        clock.advance(MATURED)
        state = librarian.state(store, clock)
        assert state["focus"] and state["locked"] and state["open_at"] == "23:00"

    def test_reports_off_hours(self, store, clock):
        clock.set("23:30")
        state = librarian.state(store, clock)
        assert not state["focus"] and state["open_at"] is None

    def test_lists_newest_first(self, store, clock):
        clock.set("23:30")
        librarian.add_video(store, VIDEO, clock=clock)
        clock.set("23:40")
        librarian.add_video(store, OTHER, clock=clock)
        assert [v["id"] for v in librarian.state(store, clock)["videos"]] == [OTHER, VIDEO]

    def test_ignores_junk_entries_written_by_hand(self, store, clock):
        _, raw = store.raw()
        raw["videos"] = ["not-an-id", VIDEO]
        store.save_library(raw)
        assert [v["id"] for v in librarian.state(store, clock)["videos"]] == [VIDEO]
