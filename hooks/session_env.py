"""SessionStart hook of the Claude Code plugin: copy the plugin options into this session.

Claude Code gives a plugin hook its options as CLAUDE_PLUGIN_OPTION_<KEY>, and a SessionStart hook
a file, CLAUDE_ENV_FILE, that it runs before each Bash command of the same session. This script
appends a line break and then exactly three lines to that file, always all three, so that a later
SessionStart of the session replaces an earlier value:

    export FO_PLUGIN_PROFILE='...'
    export FO_PLUGIN_MAX_ROUNDS='...'
    export FO_PLUGIN_FIX_FLOOR='...'

The line break first keeps the lines whole when the file ends without one. Before this script
runs, the hook command (hooks/hooks.json) appends the same three lines with empty values, with the
shell alone: when python3 is missing, fails or times out, the options of this start are not set,
and an older value of an earlier start never stays in effect.

A value goes through when it is 1 to 40 characters of ASCII letters, digits, space, ".", "_" or
"-". An absent or empty value, or one of only spaces and tabs, is written as the empty string (not
set). Any other value is written as the word "invalid", so fo_policy.resolve refuses it as it
refuses every invalid value. The script does not interpret the values: fo_policy.resolve validates
them with the validators of the config keys. It imports nothing from the skill, writes no other
file, sends nothing, prints nothing and always exits 0.

Python 3.9 or later, standard library only.
"""

import os
import re
import sys

OPTIONS = (("FO_PLUGIN_PROFILE", "CLAUDE_PLUGIN_OPTION_PROFILE"),
           ("FO_PLUGIN_MAX_ROUNDS", "CLAUDE_PLUGIN_OPTION_MAX_ROUNDS"),
           ("FO_PLUGIN_FIX_FLOOR", "CLAUDE_PLUGIN_OPTION_FIX_FLOOR"))
SAFE = re.compile(r"[A-Za-z0-9 ._-]{1,40}", re.ASCII)
INVALID = "invalid"  # fo_policy.resolve refuses it for each of the three options


def safe(value) -> str:
    """The value when it is safe to write between single quotes; the empty string when it is not
    set (absent, empty, only spaces and tabs); else the word "invalid"."""
    value = value or ""
    if not value.strip(" \t"):
        return ""
    return value if SAFE.fullmatch(value) else INVALID


def lines(env) -> str:
    return "\n" + "".join(f"export {name}='{safe(env.get(option))}'\n" for name, option in OPTIONS)


def main() -> None:
    path = os.environ.get("CLAUDE_ENV_FILE", "")
    if not path:
        return
    text = lines(os.environ)
    with open(path, "a", encoding="ascii") as f:  # one write: the three lines stay together
        f.write(text)


if __name__ == "__main__":
    try:
        main()
    except BaseException:  # noqa: BLE001 - a hook must never stop or fill a session
        pass
    sys.exit(0)
