"""args: the one rule for flags with a value, in the commands that have the review policy.

fo.py route, review, policy, triage, setup and lessons run-round read their flags with parse().
The rule is the same in each of them:

- `--flag value` and `--flag=value` are read the same;
- a value flag given twice is refused;
- a missing value, a blank value, or a value that starts with `--` (after trimming) is refused,
  so a value is never another flag and another flag is never a value (`--prompt --round=7`);
- a token that is a value is never a positional;
- a bare `--` is refused: it cannot hide a flag from these checks.

This module imports no fo_* module, reads no file and starts no process.
"""

from __future__ import annotations


class ArgError(ValueError):
    """A bad command line. The message never repeats an unknown word: it may be private text."""


def parse(args: list, value_flags, bool_flags=(), *, command: str, unknown: str = "refuse",
          positionals: bool = True) -> tuple:
    """({flag: value or True}, [positionals]) of one command line.

    unknown: "refuse" refuses a flag that is not in value_flags or bool_flags; "ignore" leaves it
    out (the commands that did that before the policy change). positionals=False refuses every
    word that is not a flag or a flag value."""
    opts, rest, i = {}, [], 0
    while i < len(args):
        tok = str(args[i])
        name, eq, inline = tok.partition("=") if tok.startswith("--") else (tok, "", "")
        if name in value_flags:
            if eq:
                value, i = inline, i + 1
            elif i + 1 < len(args):
                value, i = str(args[i + 1]), i + 2
            else:
                raise ArgError(f"{name} needs a value")
            if not value.strip() or value.strip().startswith("--"):
                raise ArgError(f"{name} needs a value")
            if name in opts:
                raise ArgError(f"{name} is given more than once")
            opts[name] = value
        elif name in bool_flags:
            if eq:
                raise ArgError(f"{name} takes no value")
            opts[name] = True
            i += 1
        elif tok.startswith("--") and (tok == "--" or unknown == "refuse"):
            raise ArgError(f"unknown argument number {i + 1}; run fo.py {command} --help")
        elif tok.startswith("--"):
            i += 1  # unknown == "ignore"
        elif positionals:
            rest.append(tok)
            i += 1
        else:
            raise ArgError(f"unknown argument number {i + 1}; run fo.py {command} --help")
    return opts, rest
