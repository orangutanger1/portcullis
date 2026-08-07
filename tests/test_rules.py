import datetime as dt

import pytest

from portcullis.config import DEFAULT_RULES
from portcullis.rules import (
    ConfigError,
    DomainSet,
    Library,
    Ruleset,
    Schedule,
    YouTubePolicy,
    extract_video_id,
    youtube_decision,
)

ALLOWED = "dQw4w9WgXcQ"
OTHER = "aBcDeFgHiJk"


def at(day: str, hhmm: str) -> dt.datetime:
    """A datetime on the given weekday of the week of 2026-08-03 (a Monday)."""
    base = dt.date(2026, 8, 3)
    offset = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"].index(day)
    hour, minute = (int(x) for x in hhmm.split(":"))
    return dt.datetime.combine(base + dt.timedelta(days=offset), dt.time(hour, minute))


@pytest.fixture
def ruleset() -> Ruleset:
    return Ruleset.parse(
        DEFAULT_RULES,
        {"videos": [ALLOWED], "playlists": ["PLreal"], "channels": ["@3blue1brown"]},
    )


# --------------------------------------------------------------------------- #
# schedule
# --------------------------------------------------------------------------- #


class TestSchedule:
    def test_default_window_boundaries_are_half_open(self, ruleset):
        assert not ruleset.is_focus(at("mon", "05:59"))
        assert ruleset.is_focus(at("mon", "06:00"))
        assert ruleset.is_focus(at("mon", "22:59"))
        assert not ruleset.is_focus(at("mon", "23:00"))

    def test_window_applies_every_day(self, ruleset):
        for day in ("mon", "wed", "sat", "sun"):
            assert ruleset.is_focus(at(day, "12:00")), day

    def test_open_at_reports_the_end_of_the_window(self, ruleset):
        assert ruleset.open_at(at("tue", "09:30")) == "23:00"
        assert ruleset.open_at(at("tue", "23:30")) is None

    def test_windows_restricted_to_named_days(self):
        schedule = Schedule.parse([{"days": ["mon", "tue"], "start": "09:00", "end": "17:00"}])
        assert schedule.is_focus(at("mon", "10:00"))
        assert not schedule.is_focus(at("wed", "10:00"))

    def test_window_wrapping_midnight_covers_both_sides(self):
        schedule = Schedule.parse([{"days": ["fri"], "start": "22:00", "end": "02:00"}])
        assert schedule.is_focus(at("fri", "23:30"))
        assert schedule.is_focus(at("sat", "01:00"))
        assert not schedule.is_focus(at("sat", "02:00"))
        assert not schedule.is_focus(at("fri", "21:00"))

    def test_adjacent_windows_report_the_far_edge(self):
        schedule = Schedule.parse(
            [
                {"days": ["mon"], "start": "06:00", "end": "12:00"},
                {"days": ["mon"], "start": "12:00", "end": "18:00"},
            ]
        )
        assert schedule.open_at(at("mon", "07:00")) == "18:00"

    @pytest.mark.parametrize("bad", ["25:00", "6:0", "noon", "12:60"])
    def test_malformed_times_are_rejected(self, bad):
        with pytest.raises(ConfigError):
            Schedule.parse([{"start": bad, "end": "10:00"}])

    def test_empty_schedule_is_rejected(self):
        with pytest.raises(ConfigError):
            Schedule.parse([])


# --------------------------------------------------------------------------- #
# domains
# --------------------------------------------------------------------------- #


class TestDomainSet:
    def test_matches_apex_and_subdomains(self):
        domains = DomainSet(["reddit.com"])
        assert "reddit.com" in domains
        assert "www.reddit.com" in domains
        assert "old.reddit.com" in domains

    def test_does_not_match_a_suffix_that_is_not_a_label_boundary(self):
        domains = DomainSet(["reddit.com"])
        assert "notreddit.com" not in domains
        assert "reddit.com.evil.test" not in domains

    def test_normalizes_case_trailing_dot_and_port(self):
        domains = DomainSet(["Reddit.COM."])
        assert "WWW.reddit.com:443" in domains

    def test_reports_the_rule_that_matched(self):
        assert DomainSet(["reddit.com"]).match("a.b.reddit.com") == "reddit.com"

    def test_unknown_host_is_unmatched(self):
        assert DomainSet(["reddit.com"]).match("example.org") is None


class TestZones:
    def test_gray_beats_blocked_so_youtube_is_never_coarse_blocked(self):
        rules = dict(DEFAULT_RULES, blocked_domains=["youtube.com"], gray_domains=["youtube.com"])
        assert Ruleset.parse(rules, {}).zone("www.youtube.com") == "gray"

    def test_unlisted_domains_are_untouched(self, ruleset):
        assert ruleset.zone("stackoverflow.com") == "allow"
        assert ruleset.decide("https://stackoverflow.com/q/1", at("mon", "10:00")).action == "allow"

    def test_blocked_domain_is_closed_only_during_focus(self, ruleset):
        assert ruleset.decide("https://reddit.com/", at("mon", "10:00")).action == "block"
        assert ruleset.decide("https://reddit.com/", at("mon", "23:30")).action == "allow"

    def test_pac_domain_list_is_the_union_of_both_sets(self, ruleset):
        domains = ruleset.proxied_domains()
        assert "youtube.com" in domains and "reddit.com" in domains
        assert domains == sorted(set(domains))


# --------------------------------------------------------------------------- #
# youtube
# --------------------------------------------------------------------------- #


def decide(ruleset, path, query="", *, when="10:00", host="www.youtube.com"):
    return ruleset.decide_parts(host, path, query, at("mon", when))


class TestYouTubeDuringFocus:
    def test_home_feed_is_closed(self, ruleset):
        assert decide(ruleset, "/").action == "block"

    @pytest.mark.parametrize("path", ["/feed/explore", "/feed/trending", "/gaming", "/playables"])
    def test_browse_surfaces_are_closed(self, ruleset, path):
        assert decide(ruleset, path).action == "block"

    def test_allowlisted_video_plays(self, ruleset):
        assert decide(ruleset, "/watch", f"v={ALLOWED}").action == "allow"

    def test_unlisted_video_is_refused(self, ruleset):
        assert decide(ruleset, "/watch", f"v={OTHER}").action == "block"

    def test_video_inside_an_allowlisted_playlist_plays(self, ruleset):
        assert decide(ruleset, "/watch", f"v={OTHER}&list=PLreal").action == "allow"

    def test_playlist_page_follows_the_playlist_allowlist(self, ruleset):
        assert decide(ruleset, "/playlist", "list=PLreal").action == "allow"
        assert decide(ruleset, "/playlist", "list=PLfake").action == "block"

    def test_search_stays_open_so_material_can_be_found(self, ruleset):
        assert decide(ruleset, "/results", "search_query=linear+algebra").action == "allow"

    def test_search_can_be_switched_off(self):
        rules = dict(DEFAULT_RULES, youtube=dict(DEFAULT_RULES["youtube"], allow_search=False))
        assert decide(Ruleset.parse(rules, {}), "/results", "search_query=x").action == "block"

    def test_subscription_feed_is_a_feed_too(self, ruleset):
        assert decide(ruleset, "/feed/subscriptions").action == "block"

    def test_allowlisted_channel_page_opens(self, ruleset):
        assert decide(ruleset, "/@3blue1brown").action == "allow"
        assert decide(ruleset, "/@3Blue1Brown/videos").action == "allow"

    def test_other_channel_pages_are_refused(self, ruleset):
        assert decide(ruleset, "/@someoneelse").action == "block"

    def test_refusal_of_a_video_asks_for_channel_verification(self, ruleset):
        assert decide(ruleset, "/watch", f"v={OTHER}").verify_channel

    def test_player_and_asset_paths_are_never_blocked(self, ruleset):
        for path in ("/s/player/base.js", "/youtubei/v1/next", "/api/timedtext", "/sw.js"):
            assert decide(ruleset, path).action == "allow", path

    def test_youtu_be_short_links_are_gated(self, ruleset):
        assert decide(ruleset, f"/{ALLOWED}", host="youtu.be").action == "allow"
        assert decide(ruleset, f"/{OTHER}", host="youtu.be").action == "block"

    def test_injection_is_requested_on_every_verdict(self, ruleset):
        assert decide(ruleset, "/watch", f"v={ALLOWED}").inject
        assert decide(ruleset, "/results", "search_query=x").inject


class TestYouTubeOutsideFocus:
    def test_everything_opens(self, ruleset):
        assert decide(ruleset, "/", when="23:30").action == "allow"
        assert decide(ruleset, "/watch", f"v={OTHER}", when="23:30").action == "allow"

    def test_surgery_still_applies_by_default(self, ruleset):
        assert decide(ruleset, "/", when="23:30").inject

    def test_surgery_can_be_limited_to_focus_hours(self):
        rules = dict(
            DEFAULT_RULES,
            youtube=dict(DEFAULT_RULES["youtube"], surgical_outside_focus=False),
        )
        assert not decide(Ruleset.parse(rules, {}), "/", when="23:30").inject

    def test_shorts_stay_closed_around_the_clock(self, ruleset):
        assert decide(ruleset, f"/shorts/{ALLOWED}", when="23:30").action == "block"

    def test_shorts_can_be_released_outside_focus(self):
        rules = dict(
            DEFAULT_RULES,
            youtube=dict(DEFAULT_RULES["youtube"], shorts_blocked_outside_focus=False),
        )
        assert decide(Ruleset.parse(rules, {}), f"/shorts/{ALLOWED}", when="23:30").action == "allow"

    def test_shorts_are_closed_during_focus_even_when_allowlisted(self, ruleset):
        assert decide(ruleset, f"/shorts/{ALLOWED}").action == "block"


class TestVideoIdExtraction:
    @pytest.mark.parametrize(
        "host,path,query",
        [
            ("www.youtube.com", "/watch", f"v={ALLOWED}"),
            ("www.youtube.com", "/watch", f"list=PL1&v={ALLOWED}&t=30"),
            ("youtu.be", f"/{ALLOWED}", "t=12"),
            ("www.youtube.com", f"/shorts/{ALLOWED}", ""),
            ("www.youtube.com", f"/embed/{ALLOWED}", ""),
            ("www.youtube.com", f"/live/{ALLOWED}", ""),
        ],
    )
    def test_recognizes_every_watch_url_shape(self, host, path, query):
        assert extract_video_id(host, path, query) == ALLOWED

    def test_rejects_ids_of_the_wrong_shape(self):
        assert extract_video_id("www.youtube.com", "/watch", "v=short") is None
        assert extract_video_id("www.youtube.com", "/watch", "") is None


class TestLibraryParsing:
    def test_discards_entries_that_cannot_be_video_ids(self):
        library = Library.parse({"videos": [ALLOWED, "nope", "", 12]})
        assert library.videos == frozenset({ALLOWED})

    def test_channel_matching_ignores_case_and_the_at_sign(self):
        library = Library.parse({"channels": ["@Veritasium"]})
        now = at("mon", "10:00")
        assert library.has_channel("veritasium", now)
        assert library.has_channel("@VERITASIUM", now)
        assert not library.has_channel("veritasiumfake", now)


class TestPolicyParsing:
    def test_unknown_keys_do_not_leak_into_the_policy(self):
        policy = YouTubePolicy.parse({"kill_comments": True, "nonsense": True})
        assert policy.kill_comments
        assert not hasattr(policy, "nonsense")

    def test_defaults_survive_a_partial_document(self):
        assert YouTubePolicy.parse({}).kill_shorts

    def test_policy_is_hashable_so_the_addon_can_cache_on_it(self):
        assert hash(YouTubePolicy.parse({})) == hash(YouTubePolicy.parse({}))


def test_rules_document_must_be_an_object():
    with pytest.raises(ConfigError):
        Ruleset.parse([])  # type: ignore[arg-type]


def test_youtube_decision_is_independent_of_the_rest_of_the_ruleset():
    decision = youtube_decision(
        "www.youtube.com", "/", "", focus=True,
        policy=YouTubePolicy(), library=Library(), now=at("mon", "10:00"),
    )
    assert decision.action == "block"
