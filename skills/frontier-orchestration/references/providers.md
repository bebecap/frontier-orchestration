# Providers: how each vendor is reached

The skill talks to each vendor through that vendor's own CLI, in read-only mode, with one
command: `fo.py ask`. There is no bridge, MCP server or background daemon. `fo.py providers`
shows what this machine has; `fo.py install` (or `setup`) chooses which providers may be used.

| Provider | Transports (auto order) | Read-only mode `fo.py ask` uses | Sign-in check |
|---|---|---|---|
| Claude | `host` (you are Claude Code: use the Agent tool), `cli` | `claude -p --permission-mode plan` | `claude auth status` |
| Codex | `cli` | `codex exec --sandbox read-only --ephemeral -o <file> -` | `codex login status` |
| Antigravity (Gemini) | `agy`, `gemini-cli` | `agy --print ... --mode plan`, `gemini --approval-mode plan` | `agy models` lists Gemini ids |

## `fo.py ask`

```
fo.py ask codex  --prompt-file review.md --cwd /path/to/repo [--model gpt-6.1-sol] [--effort high]
fo.py ask gemini --prompt "Review this plan: ..." --out answer.md
fo.py ask claude --prompt-file packet.md            # from a Codex or agy host
```

- The command is built as an argument list and run without a shell. The prompt goes on stdin
  (Claude, Codex, gemini CLI) or as one argument (agy).
- The answer is written to `--out` (default `~/.local/state/frontier-orchestration/asks/`, one new
  private file per run). The run locks that path until it ends: an old answer there is emptied
  first, so a failed run never leaves a stale verdict. A path that cannot be used (a folder, a
  symbolic link, a file with other hard links, a file you cannot write, a file another run still
  holds, or a file in a folder you cannot write) is refused before the CLI starts
  (`ask refused: ...`, exit 3, no status) and left as it is.
- Status: `ok`, `failed` (non-zero exit), `timeout` (default 30 minutes; the whole process group
  is stopped), `empty` (exit 0 but no answer). Only `ok` is a verdict.
- No model given: the CLI's own default model is used. Pick a model only when a route says so.
- A `--model` that the shipped roster (`data/roster.json`) does not list for that vendor gets one
  `warning:` line on stderr. Then the ask goes on. The rule is the rule of the telemetry tier
  `other`: the roster key, an alias or the exact id of the same vendor, in any case. A model that
  is only in your own roster override also gets the line. When the roster cannot be read, every
  model gets it. The line names the vendor, never the model text. It comes after every check
  that can refuse, just before the CLI starts. When stderr is a file, the line is in it before
  the CLI starts. To a pipe or a terminal, a thread that the call never waits for writes it, so a
  full pipe never holds up the start; the line can then come later or be lost. The exit code,
  stdout and telemetry do not change. An ask with a model outside the roster fails more often.
- From inside Claude Code, Claude is reached with the Agent tool. `fo.py ask claude` refuses on a
  Claude Code host because a same-vendor answer is not an independent review.
- Long reviews: run the command in the background (your host's background shell) and read the
  out file when it ends.

## `fo.py review`: several blind reviewers at the same time

```
fo.py review --reviewers codex:gpt-6.1-sol,codex:gpt-6-astra,gemini --prompt-file packet.md --cwd /path/to/repo --round 1
```

- `--reviewers` is a comma list of 1 to 4 entries, each `vendor` or `vendor:model`. Two equal
  entries are refused: two identical reviewers are not two opinions. A model id may have only
  letters, digits, `.`, `-` and `_`, and must not start with `-`.
- A reviewer model that the shipped roster does not list gets the `fo.py ask` warning line, with
  the reviewer position (`reviewer 2 (codex)`). The lines come after the other stderr lines,
  just before the first reviewer starts, in one write (the same rule for a pipe). A refused or
  stopped review prints none. All reviewers still run.
- Each reviewer is one `fo.py ask` child process, and all of them start at the same time. So the
  read-only command lines, refusals, statuses, timeouts and answer files are the same as for
  `fo.py ask`. `--effort`, `--cwd` and `--timeout` apply to every reviewer.
- Every reviewer gets the same prompt, through one private temp file (mode 0600) that is removed
  when the command ends. No reviewer sees the answer of another.
- One answer file per reviewer goes to `--out-dir` (default: the same private `asks` folder as
  `fo.py ask`). Two models of one vendor get two different files.
- Output: one line per reviewer, `vendor (model): status in N s -> out file`, then the wall clock
  time and the sum of the reviewer times. When a reviewer has no `ok` status, a last line names
  it: run it again, because a missing review is not an approval. `--json` prints
  `{"reviewers": [...], "wall_seconds": W, "sum_seconds": S, "all_ok": true|false}`.
- Exit 0 only when every reviewer has status `ok`, else 1. A usage problem (also an `--out-dir`
  that you cannot write or that cannot be made) is refused before any reviewer starts
  (`review refused: ...`). SIGTERM or Ctrl-C stops every reviewer and its CLI.
- The independence rule stays your duty: a reviewer of the producer's own vendor does not count
  as the independent review.
- `--profile cheap|fast|frontier` (default: `FO_PROFILE`, then `policy.profile` in the config,
  then `frontier`) is for a one-off call; a review loop sets the profile once, before the route,
  in the config or with `export FO_PROFILE=P`. To change the profile, route again. It sets the
  default `--timeout` (1800, 900 or 1800 s) and the default `--effort`
  (`medium`, `low` or none). An explicit `--timeout` or `--effort` wins. Only Codex and Gemini
  through `agy` take an effort. The Claude CLI and the `gemini` CLI have no effort flag, so they
  use their own default; when an effort is set, one stderr line names those reviewers. When you list more
  reviewers than the profile asks for, one stderr line says so (`profile cheap advises 1 reviewer
  (2 when stakes >= 0.80); 2 are listed; all 2 run`). No reviewer is dropped.
- `--round N` checks the round against the round cap of the profile (`fo.py policy`). Above the
  cap, the command stops before any reviewer starts: stderr starts with `STOP:` and names the
  three choices (ship with the residue listed, replace the mechanism, or ask the owner), and the
  exit is 1. `--over-cap "REASON"` goes on and prints one `over cap:` line. At the cap, one stderr
  line says that this is the last round and names the severities that reopen the gate: those at
  the last-round floor (the stricter of the fix floor and high) or above, so `blocker or high`, or
  `blocker` with a `blocker` fix floor.
- `--run RUN` (needs `--round N`) counts the round cap from the run note: the round cap counts fix
  rounds, the earlier rounds of the note with a request_changes row or a held finding, and an
  approve round with Held 0 never counts. The cap uses that count only when the run note proves
  it (the Rounds table that `run-round` writes and nothing else, every earlier round recorded,
  `--held` on every approve row; see `ledger.md`); else it counts N. The first stderr line names
  K: the fix-round count plus 1, or N when the note does not prove the count, and says why in a
  few generic words. Pass `fo.py triage --round K`. The STOP, the `over cap:` line and the
  last-round line follow K. K is a snapshot of the ledger: record every reviewer row of a round
  with `fo.py lessons run-round` before you start the next review. A bad run id and a run note
  that does not exist each give one `review refused:` line, exit 1, and no reviewer starts. A run
  note that cannot be read is not refused: the cap counts N. Without `--run`, `--round N` is
  your own count of the review rounds of this change.
- `--labels` (the default) adds a fixed block to the end of every reviewer prompt. It asks for
  one plain line per finding, `FINDING | <severity> | <origin> | <file>:<line> | <title>`, and one
  last line, `VERDICT | approve` or `VERDICT | request_changes`. `fo.py triage` reads only these
  exact lines; a line that looks like a label but is not exact fails closed.
  `--no-labels` sends the prompt unchanged. Both flags together are refused. Before the label
  block, `--labels` adds a fixed severity scale (high, and "at most medium" for a contrived
  config that hurts only the owner).
- `--scope full|fix` (default `full`, which adds nothing). `--scope fix` adds a fixed block: review
  only the fix diff and the closure list of the packet; a closure item that is still open is
  reported again as introduced, with the severity written at the start of its entry, also when
  the residue names it; a defect that is not on the closure list and not in the fix diff
  is pre-existing; a defect that relaxes a safety rule of the packet is introduced at any place.
- `--residue FILE` adds the text of FILE as a block of known residue that is out of scope. FILE is
  UTF-8 text of at most 8192 bytes, not empty, with no line that has FINDING or VERDICT in upper
  case, and with no NUL byte; else `review refused: ...` and no reviewer starts. A reviewer still
  reports a defect that relaxes a safety rule of the packet, also when the residue names it; only
  `--scope fix` gives such a defect the origin introduced at any place, and in a full-scope round
  the label block alone decides the origin. `--no-labels` with `--residue` or `--scope fix` is
  refused. The order of the blocks
  is: the packet, the residue, the fix scope, the severity scale, the label block.
- In a full-scope round (round 1 and the final round), give as many reviewers as the
  `reviewers` field of the route (or `fo.py policy`) says; a `--scope fix` round uses ONE
  different-vendor reviewer. The gate
  closes when every reviewer of that round approves the same commit, in a full-scope round; a
  `--scope fix` round never closes the gate. Pass `--round N` in every
  round of a review loop. Run every review of a loop with `fo.py review`, also with one
  reviewer: `fo.py ask` adds no label block, and `fo.py triage` needs an answer written under it.

The command lines above cannot be replaced from the config. An earlier `providers.<vendor>.command`
override was removed: no check could tell reliably whether a custom command line keeps the CLI
read-only. A config that still has the key loads with it ignored (never run), and `fo.py doctor`
says to delete it. If a CLI is not on `PATH`, add its folder to `FO_PATH_EXTRA`.

## Notes per CLI

- **codex**: `--sandbox read-only` is the review contract; never pass
  `--dangerously-bypass-approvals-and-sandbox`. Model ids your account can use are in
  `~/.codex/models_cache.json`; `fo.py refresh` reads it.
- **agy**: give `--print-timeout` a unit (`0s`). Do not add `--dangerously-skip-permissions`. Do
  not add `--disable-slash-commands`: with it, agy ignores `--mode plan`. `agy models` lists
  today's ids. `--add-dir` is the project folder you pass as `--cwd`, never a vendor state folder
  (`~/.gemini`, `~/.codex`, `~/.claude`).
- **gemini CLI**: needs a Gemini API key or a Google sign-in that serves the model you want.
- Wrapping a consumer subscription in third-party tooling may break the vendor's terms and can
  suspend the account. Decide that for yourself; an API key avoids the question.
- Prompts and repository content go to the vendor you call.

## Liveness check before a workflow

Send one tiny ask per provider you will use, at low effort, and read the answer:

```
fo.py ask codex  --prompt "Reply with one line: your model name. Liveness check." --effort low
fo.py ask gemini --prompt "Reply with one line: your model name. Liveness check."
```

## Failure signs

| Symptom | Meaning | Do |
|---|---|---|
| 401, 403, "Please sign in", "Not logged in" | sign-in missing | stop; the user signs in (`fo.py providers` shows how) |
| 429, `RESOURCE_EXHAUSTED`, quota | a usage window is spent | wait or use a smaller tier; no retry loop |
| "unknown model", 404 | id not offered to you today | `fo.py refresh`, use a listed id |
| status `timeout` | the CLI did not finish in time | raise `--timeout` or split the packet |
| status `empty` or `failed` | no verdict | read stderr, re-run; never count it as approve or block |
