---
description: Set up frontier-orchestration on this machine (Jev backend, providers, telemetry consent)
---

Set up the frontier-orchestration skill for this user.

A person at a terminal gets the best experience from the interactive installer:
`python3 -I "<plugin root>/skills/frontier-orchestration/scripts/fo.py" install`. Tell the user that
command. You cannot drive its terminal UI yourself, so the steps below use flags.

`FO` below means `python3 -I "<plugin root>/skills/frontier-orchestration/scripts/fo.py"`. In Claude
Code the plugin root is `${CLAUDE_PLUGIN_ROOT}`. On other hosts it is the installed plugin folder
that holds `skills/frontier-orchestration/`.

1. Run `FO setup --non-interactive`.
2. If it exits 3 ("SETUP NEEDS ANSWERS"), ask the user each listed question with its options (use
   AskUserQuestion when you have it). Never answer a question for the user, and never pick the
   telemetry answer yourself.
3. After the required answers, offer the user ONE optional question: the review profile. Give
   one line for each option, and say that `frontier` is the default on a new install:
   - `cheap`: model tier up to mid below stakes 0.50; one reviewer where the route says two, two
     at stakes 0.80 and above; effort up to medium, high at stakes 0.80 and above; a 1800-second
     review timeout; round cap 3.
   - `fast`: model tier up to mid below stakes 0.50; two reviewers where the route says two;
     effort up to low, medium at stakes 0.80 and above; a 900-second review timeout; round cap 3.
   - `frontier` (default): no tier cap; two reviewers where the route says two; no effort cap; a
     1800-second review timeout; round cap 6.
   The user can skip it: then the profile that is already set stays (`frontier` on a new
   install). `--max-rounds N` and `--fix-floor F` stay flags only: never ask them.
   An option set in the /plugin menu (Configure options) wins over the config from the next
   session.
4. Run `FO setup` again with the answers as flags (`--jev`, `--providers`, `--telemetry`). Add
   `--profile P` only when the user picked a profile; else leave it out. Without `--profile`,
   setup keeps the profile that is already set in the config (`frontier` on a new install; see
   `FO policy`).
5. If it prints "API key ... NOT FOUND", show the user the exact command it printed. The user runs
   it; never ask the user to paste a key into the chat.
6. Run `FO doctor --live` and report each FAIL or note in one line.
