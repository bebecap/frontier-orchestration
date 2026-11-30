# Providers

> `fo.py` on this page is short for `python3 -I <skill folder>/scripts/fo.py`. See
> the top of [install.md](install.md) for the skill folder.

A provider is a vendor whose models the skill may use: Claude, Codex (GPT) or Antigravity
(Gemini). The skill reaches each vendor through that vendor's own CLI, in read-only mode. There
is no bridge, MCP server or background daemon.

Agent-level detail (every flag, notes per CLI, failure signs) is in
[`references/providers.md`](../skills/frontier-orchestration/references/providers.md).

## How each vendor is reached

| Provider | Transports, in auto order | Read-only command that `fo.py ask` runs | Sign-in check |
|---|---|---|---|
| Claude | the Agent tool when you run in Claude Code; else the `claude` CLI | `claude -p --permission-mode plan` | `claude auth status` |
| Codex | the `codex` CLI | `codex exec --sandbox read-only` | `codex login status` |
| Antigravity (Gemini) | `agy`; else the `gemini` CLI | `agy --print --mode plan`; `gemini --approval-mode plan` | `agy models` lists Gemini ids |

`fo.py providers` shows, for this machine, how each vendor is reached and if its CLI is signed
in. Add `--json` for code.

## Choose providers

The installer asks which providers the skill may use. With flags:

```bash
fo.py setup --providers claude,codex,gemini
```

To turn one vendor off, or to force a transport:

```bash
fo.py config set providers.gemini.enabled false
fo.py config set providers.codex.via cli
```

For an independent review you need at least two vendors. With one vendor, `fo.py doctor` prints
a note: the different-vendor review rule cannot be met.

## Sign in

| Provider | Sign in with |
|---|---|
| Claude | `claude auth login` |
| Codex | `codex login` |
| Antigravity | run `agy`, sign in in the browser, then type `/exit` |
| gemini CLI | set `GEMINI_API_KEY`, or run `gemini` once to sign in |

`fo.py doctor --live` checks the sign-in of each enabled CLI.

## The `fo.py ask` contract

`fo.py ask` sends one prompt to one vendor and writes the answer to a file.

```bash
fo.py ask codex  --prompt-file packet.md --cwd /path/to/repo
fo.py ask gemini --prompt "Review this plan: ..." --out answer.md
fo.py ask claude --prompt-file packet.md          # from a Codex or agy host
```

Options: `--prompt-file F` or `--prompt TEXT` (or the prompt on stdin), `--model M`,
`--effort E`, `--cwd DIR`, `--out FILE`, `--timeout S`, `--json`.

The contract:

- **Read-only.** The command lines above are fixed. The config cannot replace them.
- **No shell.** The command is an argument list.
- **One answer file.** The default is a new private file in
  `~/.local/state/frontier-orchestration/asks/`. An `--out` that is a folder, a symbolic link, a
  file with other hard links, a file you cannot write, a file that another run is using, or a file
  in a folder you cannot write is refused before the CLI starts (`ask refused: ...`).
- **A status.** `ok`, `failed`, `timeout` or `empty`. Only `ok` is a verdict. Never count another
  status as approve or block.
- **The model.** `fo.py ask` uses the `--model` flag first. Without the flag, it uses
  `providers.<vendor>.model` from the config. Without both, it gives no model to the CLI, so the
  CLI uses its own default model.
- **A warning for a model outside the roster.** A `--model` that the shipped roster does not list
  for that vendor gets one `warning:` line on stderr, and the ask goes on. `fo.py review` prints
  the same line for each such reviewer. The line names the vendor, not the model. Nothing else
  changes. An ask with a model outside the roster fails more often.
- **Only the Claude `host` transport is refused.** On a Claude Code host, Claude is reached
  through the `host` transport, and `fo.py ask claude` refuses it with "you are Claude Code: use
  the Agent tool for Claude". Use the Agent tool for Claude work there.
- **A same-vendor call through a CLI is not stopped.** `fo.py ask` does not compare the vendor
  you ask with the vendor of the host. For example, `fo.py ask codex` on a Codex host runs, and
  `fo.py ask claude` on a Claude Code host runs when `providers.claude.via` is `cli`. A
  same-vendor answer is not an independent review, so the caller must keep reviews cross-vendor.
- **Routing enforces independence.** When a task in a route spec has `needs_independence: yes`,
  `fo.py route` needs its `producer_vendor` (claude, codex or gemini). It removes the candidates
  of that vendor and the judge (Jev). If no candidate is left, or `producer_vendor` is missing,
  `fo.py route` stops with "route failed: independence rule: ..." and exits 1. It then gives no
  decision for any task.
- **Route exit codes.** `fo.py route` exits 1 when the route fails (no candidate is left, the
  spec is not correct, or Jev gives an error). It exits 2 when it returns at least one REJECT
  decision (the judge picked a model that is not an allowed candidate). Else it exits 0.
- **Exit code.** 0 when the status is `ok`; 3 when the `--out` path cannot be used (no CLI starts
  and nothing is changed); else 1.

Prompts and repository content go to the vendor you call, under that vendor's terms.

## Several reviewers at once: `fo.py review`

`fo.py review` runs 1 to 4 read-only reviewers at the same time on the same prompt. Each
reviewer is blind: it does not see the other answers.

```bash
fo.py review --reviewers codex:gpt-6.1-sol,codex:gpt-6-astra,gemini --prompt-file packet.md --cwd /path/to/repo --round 1
```

Options: `--effort E`, `--timeout S`, `--out-dir DIR`, `--profile P`, `--round N`, `--run RUN`,
`--over-cap REASON`, `--scope full|fix`, `--residue FILE`, `--labels` (default) or `--no-labels`,
`--json`. The profile sets the
default timeout and effort. Only Codex and Gemini through `agy` take an effort; for Claude and
the `gemini` CLI one stderr line says that the effort is not passed. `--round N` above the round cap stops before any reviewer starts. With `--run RUN`, the round cap
counts fix rounds: the earlier rounds of that run note with a request_changes row or a held
finding. An approve round with Held 0 never counts. The cap uses that count only when the run
note proves it (every earlier round recorded with `run-round`, `--held` on every approve row);
else it counts the round number, and one stderr line says why. That count is a snapshot, so
record every reviewer row of a round with `fo.py lessons run-round` before you start the next
review.
`--labels` asks each reviewer for `FINDING` and `VERDICT` lines that `fo.py triage` sorts into
`fix now`, `owner decision` and `deferred` (see the
[pipeline reference](../skills/frontier-orchestration/references/pipeline.md#policy-profiles)),
and adds a fixed severity scale before them. `--scope fix` adds a fixed block for a fix round:
review only the fix diff and the closure list. `--residue FILE` adds the file (UTF-8, at most
8192 bytes, no line with FINDING or VERDICT in upper case) as known residue that is out of scope.
`--no-labels` with either one is refused.
`fo.py ask` adds no label block, so a review loop runs every review with `fo.py review`, also with
one reviewer. A loop sets the profile once, before the route (`fo.py config set policy.profile P`
or `export FO_PROFILE=P`); `--profile` is for a one-off call. To change the profile, route again.
It prints one line per reviewer
with its status, then the wall-clock seconds and the sum of the reviewer times. It exits 0 only
when every reviewer has status `ok`. Any other status is no verdict: run it again, and never
count it as approve or block. An `--out-dir` that is not a folder, that you cannot write, or that
cannot be made is refused before any reviewer starts.

## Before a workflow

Send one tiny ask to each provider you will use, and read the answer:

```bash
fo.py ask codex  --prompt "Reply with one line: your model name. Liveness check." --effort low
fo.py ask gemini --prompt "Reply with one line: your model name. Liveness check."
```

`fo.py refresh` lists the models each CLI offers today. Use an id from that list.

Next: [telemetry.md](telemetry.md).
