import datetime as dt

import pytest

from portcullis import programs
from portcullis.blocked_game import message
from portcullis.config import DEFAULT_RULES
from portcullis.rules import ProgramSet, Ruleset

FOCUS = dt.datetime(2026, 8, 7, 12, 0)  # inside the default 06:00-23:00 window
OPEN = dt.datetime(2026, 8, 7, 2, 0)


def ruleset(**overrides) -> Ruleset:
    return Ruleset.parse(dict(DEFAULT_RULES, **overrides), {})


class TestProgramSet:
    def test_matches_a_bare_name_anywhere_on_disk(self):
        pset = ProgramSet(["steam.exe"])
        assert pset.match(r"D:\Portable\Steam\steam.exe") == "steam.exe"
        assert pset.match("STEAM.EXE") == "steam.exe"

    def test_globs_names(self):
        assert ProgramSet(["ppsspp*.exe"]).match(r"C:\emu\PPSSPPWindows64.exe")

    def test_a_directory_entry_covers_everything_beneath_it(self):
        pset = ProgramSet([r"C:\Games\steamapps\common"])
        assert pset.match(r"C:\Games\steamapps\common\Factorio\bin\factorio.exe")
        assert pset.match(r"C:\Games\steamapps\common\anything-installed-later.exe")

    def test_a_directory_entry_does_not_match_a_bare_name(self):
        """A process whose full path we cannot read must not be killed on a hunch."""
        assert ProgramSet([r"C:\Games\steamapps\common"]).match("factorio.exe") is None

    def test_separators_and_case_do_not_matter(self, monkeypatch):
        monkeypatch.setenv("ProgramFiles", r"C:\Program Files")
        pset = ProgramSet([r"%ProgramFiles%\Epic Games"])
        assert pset.match("C:/PROGRAM FILES/epic games/Fortnite/game.exe")

    def test_expands_environment_variables(self, monkeypatch):
        monkeypatch.setenv("ProgramFiles", r"C:\PF")
        assert ProgramSet([r"%ProgramFiles%\Epic Games"]).match(r"C:\PF\Epic Games\a.exe")

    def test_unknown_variables_are_left_alone_rather_than_matching_everything(self):
        pset = ProgramSet([r"%NoSuchVar%\Games"])
        assert pset.match(r"C:\Games\a.exe") is None

    def test_per_user_variables_cover_every_profile(self, monkeypatch):
        """The reaper runs as SYSTEM, where %LocalAppData% is the service profile.

        Expanding it against that environment would match nothing, so a rule
        naming a game under AppData has to reach into all of C:\\Users."""
        monkeypatch.setenv("SystemDrive", "C:")
        monkeypatch.setenv("LocalAppData", r"C:\Windows\system32\config\systemprofile\AppData\Local")
        pset = ProgramSet([r"%LocalAppData%\Roblox"])
        assert pset.match(r"C:\Users\ada\AppData\Local\Roblox\Versions\v1\RobloxPlayerBeta.exe")
        assert pset.match(r"C:\Users\bob\AppData\Local\Roblox\Versions\v1\RobloxPlayerBeta.exe")
        assert pset.match(r"C:\Users\ada\AppData\Local\Discord\Discord.exe") is None

    def test_a_top_level_directory_stays_a_path_rule(self):
        """``\\XboxGames`` loses its separator when normalised; if that demoted it
        to a file name it would silently match nothing."""
        pset = ProgramSet([r"\XboxGames"])
        assert pset.names == ()
        assert pset.match(r"C:\XboxGames\Roblox\Content\RobloxPlayerBeta.exe")

    def test_the_defaults_close_the_games_that_ship_via_the_xbox_app(self):
        pset = ruleset().programs
        assert pset.match(r"C:\XboxGames\Roblox\Content\RobloxPlayerBeta.exe")
        assert pset.match(r"C:\XboxGames\Minecraft for Windows\Content\Minecraft.Windows.exe")
        assert pset.match(r"C:\Program Files (x86)\Minecraft Launcher\MinecraftLauncher.exe")
        # Java Minecraft runs as javaw.exe; only its location gives it away.
        assert pset.match(
            r"C:\Program Files (x86)\Minecraft Launcher\runtime\jre-x64\bin\javaw.exe"
        )

    def test_leaves_unlisted_programs_alone(self):
        assert ruleset().programs.match(r"C:\Windows\System32\notepad.exe") is None
        assert ruleset().programs.match(r"C:\Program Files\Git\git.exe") is None

    def test_names_are_only_the_hookable_entries(self):
        pset = ProgramSet(["steam.exe", r"C:\Games\common"])
        assert pset.names == ("steam.exe",)

    def test_length_and_iteration_cover_both_kinds(self):
        pset = ProgramSet(["steam.exe", r"C:\Games\common", " ", ""])
        assert len(pset) == 2
        assert set(pset) == {"steam.exe", "c:/games/common"}


class TestSchedule:
    def test_blocked_only_during_focus_hours(self):
        rules = ruleset()
        assert rules.program_blocked(r"C:\x\steam.exe", FOCUS) == "steam.exe"
        assert rules.program_blocked(r"C:\x\steam.exe", OPEN) is None

    def test_defaults_cover_the_big_launchers_and_steam_libraries(self):
        rules = ruleset()
        assert rules.program_blocked(r"C:\Program Files (x86)\Steam\steam.exe", FOCUS)
        assert rules.program_blocked(r"D:\SteamLibrary\steamapps\common\Dota 2\dota2.exe", FOCUS)


class TestDoomed:
    def test_selects_matching_processes(self):
        table = [(1000, r"C:\x\steam.exe"), (1001, r"C:\Windows\explorer.exe")]
        hits = list(programs.doomed(ruleset(), table, FOCUS, self_pid=9))
        assert hits == [(1000, r"C:\x\steam.exe", "steam.exe")]

    def test_never_touches_critical_system_images(self):
        table = [(1002, r"C:\Windows\System32\lsass.exe")]
        rules = ruleset(blocked_programs=["lsass.exe"])
        assert list(programs.doomed(rules, table, FOCUS, self_pid=9)) == []

    def test_never_kills_the_supervisor_itself(self):
        table = [(9, r"C:\ProgramData\Portcullis\.venv\Scripts\python.exe")]
        rules = ruleset(blocked_programs=["python.exe"])
        assert list(programs.doomed(rules, table, FOCUS, self_pid=9)) == []

    def test_is_quiet_outside_focus_hours(self):
        table = [(1000, r"C:\x\steam.exe")]
        assert list(programs.doomed(ruleset(), table, OPEN, self_pid=9)) == []


class TestIfeo:
    def test_is_inert_off_windows(self):
        """Guards the import path used by tests and by the Linux dev loop."""
        assert programs.apply_ifeo(["steam.exe"]) is False
        assert programs.clear_ifeo() is None
        assert programs.running_processes() == []
        assert programs.reap(ruleset(), FOCUS) == []

    def test_debugger_command_invokes_the_stub(self):
        command = programs.debugger_command("/usr/bin/python3")
        assert command.endswith("-m portcullis.blocked_game")
        assert command.startswith('"')


class TestBlockedGameStub:
    def test_names_the_program_and_when_it_reopens(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PORTCULLIS_HOME", str(tmp_path))
        text = message([r"C:\x\steam.exe", "-silent"], FOCUS)
        assert "steam.exe" in text
        assert "focus hours" in text

    def test_survives_an_unreadable_ruleset(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PORTCULLIS_HOME", str(tmp_path))
        (tmp_path).mkdir(exist_ok=True)
        (tmp_path / "rules.json").write_text("{ not json", encoding="utf-8")
        assert "steam.exe" in message([r"C:\x\steam.exe"], FOCUS)


@pytest.mark.parametrize("focus,expected", [(True, True), (False, False)])
def test_enforcer_only_hooks_during_focus(monkeypatch, tmp_path, focus, expected):
    from portcullis.config import Paths
    from portcullis.enforcer import Enforcer

    seen: list = []
    monkeypatch.setattr(programs, "apply_ifeo", lambda names, command=None: seen.append(tuple(names)))
    monkeypatch.setattr(programs, "reap", lambda rules, now: [])
    enforcer = Enforcer(Paths(tmp_path))
    enforcer.apply_programs(ruleset(), focus, FOCUS if focus else OPEN)
    assert bool(seen and seen[0]) is expected
