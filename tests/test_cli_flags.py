"""An unknown flag is named, not swallowed by the required-argument error.

destructive-flag-safety 4.9. These verbs already refused with rc=2 before the
fix -- nothing here asserts "does not write", because nothing ever wrote. What
is asserted is that the REASON reaches the operator: the message must name the
mistyped token rather than the positional it displaced.
"""

from __future__ import annotations

import argparse

import pytest

from otaman_bridge.cli_flags import refuse_unknown_flags


def _subparser_parser() -> argparse.ArgumentParser:
    """An `afk`/`bridge`-shaped parser: required subcommand, per-sub options."""
    p = argparse.ArgumentParser(prog="t")
    subs = p.add_subparsers(dest="subcommand", required=True)
    on = subs.add_parser("on")
    on.add_argument("duration", nargs="?")
    on.add_argument("--reason")
    subs.add_parser("off")
    return p


def _positional_parser() -> argparse.ArgumentParser:
    """A `ping`-shaped parser: required positional with nargs='+'."""
    p = argparse.ArgumentParser(prog="t")
    p.add_argument("message", nargs="+")
    p.add_argument("--account")
    return p


class TestNamesTheFlag:
    @pytest.mark.parametrize(
        ("build", "argv"),
        [
            (_subparser_parser, ["--zzz-not-a-flag"]),
            (_subparser_parser, ["on", "--zzz-not-a-flag"]),
            (_positional_parser, ["--zzz-not-a-flag"]),
            (_positional_parser, ["hello", "--zzz-not-a-flag"]),
        ],
    )
    def test_unknown_flag_is_named(self, build, argv, capsys):
        with pytest.raises(SystemExit) as exc:
            refuse_unknown_flags(build(), argv)
        assert exc.value.code == 2
        assert "--zzz-not-a-flag" in capsys.readouterr().err

    def test_the_regression_case_the_fix_exists_for(self, capsys):
        """No positional supplied: argparse would have said 'required: subcommand'."""
        with pytest.raises(SystemExit):
            refuse_unknown_flags(_subparser_parser(), ["--dry-run"])
        err = capsys.readouterr().err
        assert "--dry-run" in err
        assert "required" not in err


class TestLeavesTheNormalPathAlone:
    @pytest.mark.parametrize(
        ("build", "argv"),
        [
            (_subparser_parser, ["on"]),
            (_subparser_parser, ["on", "2h"]),
            (_subparser_parser, ["on", "--reason", "x"]),  # subparser option is KNOWN
            (_subparser_parser, ["off"]),
            (_positional_parser, ["hello"]),
            (_positional_parser, ["hello", "--account", "a"]),
            (_positional_parser, ["-5"]),  # negative number, not a flag
            (_positional_parser, ["-"]),  # bare hyphen, not a flag
        ],
    )
    def test_known_argv_is_a_noop(self, build, argv):
        refuse_unknown_flags(build(), argv)  # must not raise

    def test_subparser_option_is_reached_via_choices(self):
        """The known set is DERIVED from the parser, so `--reason` is not refused.

        A hand-listed set beside the definition would miss it; this is the
        property that makes core's `known_options` walk `action.choices`.
        """
        refuse_unknown_flags(_subparser_parser(), ["on", "--reason", "late"])

    def test_help_is_not_refused(self):
        refuse_unknown_flags(_positional_parser(), ["--help"])


class TestArgvDefault:
    def test_none_argv_reads_sys_argv(self, monkeypatch, capsys):
        monkeypatch.setattr("sys.argv", ["prog", "--zzz-not-a-flag"])
        with pytest.raises(SystemExit):
            refuse_unknown_flags(_positional_parser(), None)
        assert "--zzz-not-a-flag" in capsys.readouterr().err


class TestEachVerbIsActuallyWired:
    """The helper being correct is not the same as the verbs CALLING it.

    Found by sabotage: deleting the `refuse_unknown_flags` call from `afk`
    left every other test in this file green, because they exercise the helper
    in isolation. These are the tests that fail when a call site is removed --
    covering the helper is not covering the wiring.

    Safe to invoke for real: the guard raises SystemExit(2) before `parse_args`,
    and without the guard `parse_args` also exits 2. Neither arm reaches the
    verb's work, so no AFK state is toggled and no notification is sent.
    """

    @pytest.mark.parametrize(
        ("module_path", "main_name"),
        [
            ("otaman_bridge.afk", "main"),
            ("otaman_bridge.ping", "main"),
            ("otaman_bridge.cli", "main"),
        ],
    )
    def test_verb_names_an_unknown_flag(self, module_path, main_name, capsys):
        import importlib

        main = getattr(importlib.import_module(module_path), main_name)
        with pytest.raises(SystemExit) as exc:
            main(["--zzz-not-a-flag"])
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert "--zzz-not-a-flag" in err, f"{module_path} did not name the flag: {err!r}"
        assert "required" not in err, f"{module_path} reported the missing positional instead"
