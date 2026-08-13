from portcullis.config import DEFAULT_RULES, sync_defaults
from portcullis.rules import Ruleset


class TestSyncDefaults:
    """``rules.json`` is written once at install time and never revisited, so
    without this every later addition to the defaults is dead code."""

    def test_supplies_a_key_the_file_predates(self):
        rules = {"schedule": DEFAULT_RULES["schedule"]}
        notes = sync_defaults(rules)

        assert "added blocked_programs" in notes
        assert rules["blocked_programs"] == DEFAULT_RULES["blocked_programs"]

    def test_a_rules_file_with_no_programs_launches_everything_until_synced(self):
        """The bug this exists for: an install predating blocked_programs."""
        rules = {k: v for k, v in DEFAULT_RULES.items() if k != "blocked_programs"}
        roblox = r"C:\XboxGames\Roblox\Content\RobloxPlayerBeta.exe"

        assert Ruleset.parse(rules, {}).programs.match(roblox) is None
        sync_defaults(rules)
        assert Ruleset.parse(rules, {}).programs.match(roblox)

    def test_blocklists_grow_and_keep_what_was_added_by_hand(self):
        rules = {"blocked_domains": ["example.invalid", "tiktok.com"]}
        notes = sync_defaults(rules)

        assert rules["blocked_domains"][:2] == ["example.invalid", "tiktok.com"]
        assert set(DEFAULT_RULES["blocked_domains"]) <= set(rules["blocked_domains"])
        assert "tiktok.com" not in notes  # merged, not duplicated
        assert rules["blocked_domains"].count("tiktok.com") == 1

    def test_a_customised_value_is_never_overwritten(self):
        mine = [{"days": ["mon"], "start": "09:00", "end": "17:00"}]
        rules = {"schedule": mine, "decommission_delay_hours": 96}
        sync_defaults(rules)

        assert rules["schedule"] == mine
        assert rules["decommission_delay_hours"] == 96

    def test_youtube_gains_new_switches_without_losing_old_answers(self):
        rules = {"youtube": {"kill_comments": True}}
        sync_defaults(rules)

        assert rules["youtube"]["kill_comments"] is True
        assert set(rules["youtube"]) == set(DEFAULT_RULES["youtube"])

    def test_is_idempotent(self):
        rules = {}
        sync_defaults(rules)
        assert sync_defaults(rules) == []


class TestDefaultBlocklist:
    def test_covers_the_public_media_indexes(self):
        rules = Ruleset.parse(DEFAULT_RULES, {})

        for domain in ("fmhy.net", "everythingmoe.com", "1337x.to", "animepahe.pw"):
            assert rules.zone(domain) == "blocked", domain

    def test_leaves_work_reachable(self):
        """The indexes list developer tooling and reference sites alongside the
        streaming sites; blocking those breaks work rather than a habit."""
        rules = Ruleset.parse(DEFAULT_RULES, {})

        for domain in ("github.com", "gitlab.com", "google.com", "wikipedia.org",
                       "signal.org", "7-zip.org", "videolan.org"):
            assert rules.zone(domain) == "allow", domain

    def test_youtube_stays_gray(self):
        """Listing it as blocked would kill the curated library it exists for."""
        rules = Ruleset.parse(DEFAULT_RULES, {})

        assert rules.zone("youtube.com") == "gray"
