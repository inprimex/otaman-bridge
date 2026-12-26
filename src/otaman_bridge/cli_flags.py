"""Refuse an unknown flag by NAME, before argparse's required-argument error.

destructive-flag-safety 4.9. argparse already names an unrecognised option when
it reaches that check -- but a missing required positional or subcommand is
reported FIRST, so ``otaman afk --zzz`` says "required: subcommand" and never
mentions the flag the operator actually mistyped.

Nothing here changes exit status or writes anything: these verbs already refused
with rc=2 (measured 2026-12-26, and independently by cli-agent's dfs 4.1 re-run).
The defect was only that the message named the wrong problem.

The known-option set is DERIVED from the parser (``otaman_core.argparse_flags``
walks ``action.choices``, so subparser options are reached) rather than
hand-listed beside it -- a hand-written set beside an argparse definition is two
descriptions of one thing, and the one not executed goes stale.

Imported from otaman-core, never otaman-cli: the dependency direction is
cli -> bridge, so a bridge import of cli would invert it (core #171 hosts the
helper for exactly this reason).
"""

from __future__ import annotations

import argparse
import sys

from otaman_core.argparse_flags import unknown_argparse_flags


def refuse_unknown_flags(parser: argparse.ArgumentParser, argv: list[str] | None = None) -> None:
    """``parser.error`` naming every flag-shaped token *parser* does not accept.

    Call immediately BEFORE ``parse_args`` so the naming beats argparse's
    required-argument error. No-op when every token is known, so the normal
    path is untouched and a legitimate flag still reaches the parser.

    The wording matches argparse's own "unrecognized arguments: ..." rather than
    inventing a second phrasing for one condition -- the point is that the
    message is reached, not that it reads differently.
    """
    tokens = sys.argv[1:] if argv is None else argv
    unknown = unknown_argparse_flags(parser, list(tokens))
    if unknown:
        parser.error(f"unrecognized arguments: {' '.join(unknown)}")


__all__ = ["refuse_unknown_flags"]
