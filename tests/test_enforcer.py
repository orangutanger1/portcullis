import json
import re

from portcullis.config import DEFAULT_RULES
from portcullis.enforcer import (
    HOSTS_BEGIN,
    HOSTS_END,
    PROXY_ENDPOINT,
    hosts_block,
    pac_script,
    splice_hosts,
)
from portcullis.rules import Ruleset

BASE_HOSTS = "127.0.0.1 localhost\n::1 localhost\n"


def ruleset() -> Ruleset:
    return Ruleset.parse(DEFAULT_RULES, {})


class TestPac:
    def test_routes_listed_domains_to_the_proxy(self):
        script = pac_script(ruleset())
        table = json.loads(re.search(r"var PC = (\{.*?\});", script, re.S).group(1))
        assert "reddit.com" in table and "youtube.com" in table
        assert PROXY_ENDPOINT in script

    def test_leaves_everything_else_direct(self):
        assert 'return "DIRECT"' in pac_script(ruleset())

    def test_is_stable_across_calls_so_browsers_never_see_churn(self):
        assert pac_script(ruleset()) == pac_script(ruleset())

    def test_does_not_vary_with_the_schedule(self):
        """Platform policy refreshes slowly; the PAC must be time-invariant."""
        early = dict(DEFAULT_RULES, schedule=[{"start": "00:00", "end": "01:00"}])
        late = dict(DEFAULT_RULES, schedule=[{"start": "12:00", "end": "13:00"}])
        assert pac_script(Ruleset.parse(early, {})) == pac_script(Ruleset.parse(late, {}))


class TestHostsBlock:
    def test_covers_apex_and_www(self):
        block = hosts_block(Ruleset.parse(dict(DEFAULT_RULES, blocked_domains=["a.test"]), {}))
        assert "0.0.0.0 a.test" in block
        assert "0.0.0.0 www.a.test" in block

    def test_is_delimited_by_markers(self):
        block = hosts_block(ruleset())
        assert block.startswith(HOSTS_BEGIN) and block.endswith(HOSTS_END)

    def test_omits_gray_domains_so_the_proxy_can_still_reach_them(self):
        assert "youtube.com" not in hosts_block(ruleset())


class TestSplice:
    def test_appends_the_managed_region(self):
        out = splice_hosts(BASE_HOSTS, hosts_block(ruleset()))
        assert out.startswith("127.0.0.1 localhost")
        assert HOSTS_BEGIN in out and HOSTS_END in out

    def test_removes_the_managed_region(self):
        with_block = splice_hosts(BASE_HOSTS, hosts_block(ruleset()))
        assert splice_hosts(with_block, None) == BASE_HOSTS

    def test_is_idempotent(self):
        block = hosts_block(ruleset())
        once = splice_hosts(BASE_HOSTS, block)
        assert splice_hosts(once, block) == once

    def test_preserves_unrelated_entries_on_both_sides(self):
        messy = f"1.1.1.1 a\n{HOSTS_BEGIN}\n0.0.0.0 stale\n{HOSTS_END}\n2.2.2.2 b\n"
        out = splice_hosts(messy, None)
        assert "1.1.1.1 a" in out and "2.2.2.2 b" in out
        assert "stale" not in out

    def test_always_ends_with_a_newline(self):
        assert splice_hosts("1.1.1.1 a", hosts_block(ruleset())).endswith("\n")
