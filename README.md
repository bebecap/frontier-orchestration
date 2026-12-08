<p align="center">
  <img src="assets/logo.svg" width="88" height="88" alt="Frontier Orchestration logo" />
</p>

<h1 align="center">Frontier Orchestration</h1>

<p align="center">
  Route high-stakes work across Claude, Codex and Gemini: a decision engine picks the model for
  each task, and a model from a different vendor reviews the result.
</p>

<p align="center">
  <a href="https://github.com/bebecap/frontier-orchestration/actions/workflows/ci.yml"><img src="https://github.com/bebecap/frontier-orchestration/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT" /></a>
  <a href="docs/install.md"><img src="https://img.shields.io/badge/python-3.9%2B-blue.svg" alt="Python 3.9+" /></a>
</p>

<p align="center">
  <a href="#install">Install</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#results">Results</a> ·
  <a href="#for-agents">For agents</a> ·
  <a href="docs/README.md">Docs</a> ·
  <a href="#privacy-and-telemetry">Privacy</a>
</p>

<img src="assets/readme/hero.svg" width="1200" height="420" alt="Route, then review. Three demo tasks go through the decision engine with the local rules: repo_sweep has stakes 0.40, so it acts on sonnet (Claude), and its next step is review one by a reviewer from a different vendor. estimate_review, an estimate that Claude produced, has stakes 0.85 and escalates: Claude is excluded as the producer, gpt-6-astra is tied with three other models, the caller breaks the tie, and the next step is review two. arithmetic_audit has stakes 0.10, acts on haiku and gets a code check (review tests)." />

- **Route.** `fo.py route` picks a model for each task and gates the pick: `act`, `ESCALATE` or
  `REJECT`. Each decision also gets a review tier and an effort level.
- **Review.** `fo.py review` runs 1 to 4 blind read-only reviewers on the same prompt, all at the
  same time. `fo.py triage` sorts their findings into `fix now`, `owner decision` and `deferred`.
- **Learn.** `fo.py lessons` keeps a learning ledger of lessons, runs and the time per stage:
  recall before a run; record after it.

Also: `fo.py plan`, `ask`, `eval`, `doctor`. Command list: `fo.py --help`.

## Install

<img src="assets/readme/install.svg" width="1200" height="420" alt="Install in Claude Code: /plugin marketplace add bebecap/frontier-orchestration, then /plugin install frontier-orchestration@frontier-orchestration, then /frontier-orchestration:setup, which asks for the decision engine, the providers and the telemetry choice. The same skill installs in Codex with codex plugin marketplace add and codex plugin add, and in any SKILL.md agent with npx skills add." />

Requirements: Python 3.9 or later, on macOS or Linux. The skill uses only the Python standard
library.

**Claude Code** (in a session), then run `/frontier-orchestration:setup`:

```
/plugin marketplace add bebecap/frontier-orchestration
/plugin install frontier-orchestration@frontier-orchestration
```

**Any agent that reads `SKILL.md`** ([skills.sh](https://skills.sh)):

```bash
npx skills add bebecap/frontier-orchestration --skill frontier-orchestration
```

Then ask your agent, for example: "Route this estimate review across vendors and tell me which
model should review it." It runs `fo.py route` and returns one decision per task: `act`,
`ESCALATE` or `REJECT`.

<details>
<summary><b>Other hosts: Codex, Antigravity, manual</b></summary>

**OpenAI Codex**

```bash
codex plugin marketplace add bebecap/frontier-orchestration
codex plugin add frontier-orchestration@frontier-orchestration
```

**Antigravity (agy)**

```bash
git clone https://github.com/bebecap/frontier-orchestration
agy plugin install ./frontier-orchestration
```

**Manual.** Clone the repository and run the command line from the clone. Or copy the folder
`skills/frontier-orchestration/` into the skills folder of your agent (for Claude Code:
`~/.claude/skills/`). The skill folder holds everything it needs.

[`npm/`](npm/README.md) holds a one-command installer prototype. It is not published, so
`npx frontier-orchestration` does not work from the npm registry. To try it from a local
tarball, see [npm/README.md](npm/README.md).
</details>

<details>
<summary><b>Try a route with no setup, no network and no key</b></summary>

```
$ FO_JEV_BACKEND=off python3 -I skills/frontier-orchestration/scripts/fo.py route --demo
task              model               conf  stakes  decision
--------------------------------------------------------------
repo_sweep        sonnet               -      0.40  act
estimate_review   gpt-6-astra          -      0.85  ESCALATE
arithmetic_audit  haiku                -      0.10  act
```

`fo.py` is short for `python3 -I <skill folder>/scripts/fo.py`.
</details>

Full guide, plugin options and engine choice: [docs/install.md](docs/install.md).

## How it works

<img src="assets/readme/loop.svg" width="1200" height="420" alt="The review loop: two blind reviewers check one frozen commit. In round 1 gpt-6.1-sol requests changes and gpt-6-astra approves; they report findings in the label format FINDING, severity, origin, file:line and title. fo.py triage sorts them into fix now, owner decision and deferred, and only the fix now items are fixed. In round 2 of 6 (the frontier profile's round cap) every reviewer approves the same commit, and the gate closes." />

The engine is a System One model ("Jev"): it returns typed answers and probabilities, not text.
The gate acts when confidence is 0.80 or more, or stakes are below 0.50; a near-tie on a costly
task escalates. For a code change, the gate closes when every reviewer of a full-scope round
approves the same commit. Details: [docs/how-it-works.md](docs/how-it-works.md).

<details>
<summary><b>Choose a decision engine</b></summary>

Choose TypeSafe Jev (hosted), OpenJev (self-hosted, open weights), OpenJev on Codiv, any
compatible server, or `off` (local rules). Self-hosted OpenJev on a Mac needs Apple silicon and
a download of about 14 GB; plan for 24 GB of memory or more. Self-hosted OpenJev on Linux needs an
NVIDIA GPU and Docker with the NVIDIA runtime. The hosted engines (TypeSafe Jev, OpenJev on Codiv)
and `off` work on any macOS or Linux machine.
</details>

## Results

<img src="assets/readme/results.svg" width="1200" height="420" alt="Measured on 2026-11-16 with fo.py eval all --repeat 2: 12 of 20 labeled tasks routed below frontier tier; 8 of 9 high-stakes tasks kept on frontier or top models; routing pick accuracy 1.00 for TypeSafe Jev against 0.60 for the local-rules baseline; about 0.2 s per decision on the hosted engine (p50). No dollar saving was measured." />

Measured on 2026-11-16 with `fo.py eval all --repeat 2`. No dollar or percentage saving was
measured. The datasets are small: 24 sanity questions and 20 routing tasks. Method:
[docs/eval.md](docs/eval.md). Cost evidence: [docs/cost.md](docs/cost.md).

<details>
<summary><b>Every engine, and the limits</b></summary>

| Engine | Sanity | Routing pick | Stakes | Brier | Time per request (p50) |
|---|---|---|---|---|---|
| TypeSafe Jev (hosted) | 1.000 | 1.00 | 0.889 | 0.081 | about 0.2 s |
| OpenJev, compact (mxfp4) | 1.000 | 0.85 | 0.833 | 0.107 | about 2.3 to 2.6 s sanity, 2.2 s routing |
| OpenJev, standard (4-bit) | 0.958 | 0.90 | 0.778 | 0.155 | about 0.9 s sanity, 2.3 s routing |
| `off` (local heuristic) | skipped | 0.60 | 0.778 | 0.132 | no network call |

- A difference of one or two cases is noise.
- OpenJev times change from run to run on the same machine. The standard build's times are from
  the first build comparison, where the compact build measured about 1.0 s sanity. See the run
  log in [docs/eval.md](docs/eval.md#run-log).
- The evidence counts which tier each pick went to. It does not measure a bill or the quality
  of the work done by the cheaper model. Measure both on your own workload.
- Not every engine wins: the standard OpenJev build scored 0.958 on sanity, and both OpenJev
  builds picked less accurately than TypeSafe Jev (0.85 and 0.90 against 1.00).
</details>

## For agents

<details>
<summary><b>The agent recipe: setup, route, review loop, record</b></summary>

`FO` means `python3 -I "<skill folder>/scripts/fo.py"`. In Claude Code the skill folder is
`${CLAUDE_SKILL_DIR}`.

1. `FO doctor`. If there is no config: `FO setup --non-interactive`. Exit 3 prints questions.
   Ask the user each one. Never answer for the user, above all the telemetry question.
2. `FO doctor --live`, then `FO refresh`, then `FO lessons recall --tags <kind>,<project>`.
3. For several tasks with `depends_on` and `writes`: `FO plan tasks.json`. Run one wave at a
   time, one worktree per writer task.
4. Set the profile once, before the route: `FO config set policy.profile P`, or
   `export FO_PROFILE=P` for the session. In a Claude Code session, a profile set in the /plugin
   menu wins over the config (not over `FO_PROFILE`); `FO policy` shows the profile in effect and
   its source. Keep that one profile for route, review, triage and
   run-round, and do not pass `--profile` to a command inside the loop. To change the profile,
   route again. Then `FO route --check tasks.json`, then `FO route tasks.json --json`. Act,
   escalate or stop. Follow the `review` and `effort` fields of each decision.
5. Open the run note first: `FO lessons run-new --id RUN --project <slug> --artefact code --title <title>`.
   Run every review of the loop with `FO review`, also with one reviewer, so that each reviewer
   gets the label block.
   List as many reviewers as the `reviewers` field of the decision says (or `FO policy`). For two
   reviewers and a Claude producer, use
   `FO review --reviewers codex:gpt-6.1-sol,codex:gpt-6-astra --prompt-file packet.md --cwd <repo> --round N`;
   for one, list one reviewer. `FO ask` is for a second opinion outside the loop: `FO triage`
   needs an answer written under the label block. Only status `ok` is a verdict. Then
   `FO triage <answer files> --round N`: fix only the `fix now` list, give the `owner decision`
   list to the owner, and write the `deferred` list into the run note. Right after triage, record
   each reviewer's row with
   `FO lessons run-round RUN --round N --reviewer <id> --verdict <verdict> --cause <cause> --held <count>`,
   before the next review. Pass `--held` on every approve row: `--held` on a row is the number
   of that reviewer's findings that held (0 for a reviewer that found nothing), never the round
   total. Stop at the round cap (`FO policy`): it counts review rounds. The design pass on the
   spec is optional, and only for a change that touches a safety rule or a route with reviewers;
   it does not apply to a route that gives `review=tests`. When you do one, do it before the
   build and triage it. Round 1 has the full scope. After each fix, at most one round can be a
   fix round with `--scope fix` and one different-vendor reviewer. The fix-scoped round is
   optional: skip it and go to the full-scope round when the fix adds a mechanism (a new parse,
   fallback, lock, cache or flag) or touches a safety rule that the packet names. After the fix
   round, or instead of it, the next review is a full-scope round. When a full-scope round after
   a fix still gives `fix now` items: one more fix and one more full-scope round at most, then the
   STOP choices (the loop budget: SKILL.md section 8). Start a `--scope fix` round only while N is
   below the cap: round N equal to the cap is a full-scope round, with the reviewer count of the
   route. Known residue that the owner accepted goes in `--residue FILE`. The gate closes when
   every reviewer of that round approves the same commit, in a full-scope round. A fix round
   never closes the gate: before ship, one final full-scope round on the final commit closes it
   (SKILL.md section 8).
6. Record the stages: `FO lessons run-time RUN --stage <stage> --seconds N` per stage, then
   `run-close` and `lint`. Over a week: `FO lessons rounds --since <date>`.

Exit codes: 0 ok; 1 failure (also a `plan` refusal); 2 `route` REJECT (or an `eval` error); 3
`setup` needs answers (or `ask` cannot use its `--out` path; no CLI starts). `review` exits 0 only when every reviewer has status `ok`.
Full rules: [SKILL.md](skills/frontier-orchestration/SKILL.md). Repository map: [llms.txt](llms.txt).
</details>

## Update and uninstall

<details>
<summary><b>Commands per host, and where the files are</b></summary>

| Host | Update | Uninstall |
|---|---|---|
| Claude Code | `claude plugin marketplace update frontier-orchestration`, then `claude plugin update frontier-orchestration@frontier-orchestration` | `claude plugin uninstall frontier-orchestration@frontier-orchestration` |
| Codex | `codex plugin marketplace upgrade frontier-orchestration` | `codex plugin remove frontier-orchestration@frontier-orchestration` |
| Antigravity | `git pull` in the clone, then install again | `agy plugin uninstall frontier-orchestration` |
| skills.sh | `npx skills update frontier-orchestration` | `npx skills remove frontier-orchestration` |

The skill keeps its files in `~/.config/frontier-orchestration/` (config),
`~/.local/state/frontier-orchestration/` (state, telemetry log) and
`~/.local/share/frontier-orchestration/` (ledger, OpenJev). Delete them to remove everything.
</details>

Something fails? Run `fo.py doctor --live` first, then see
[docs/troubleshooting.md](docs/troubleshooting.md).

## Privacy and telemetry

Telemetry is off unless you opt in. It never sends prompts, paths or output. `DO_NOT_TRACK=1`
turns it off. See [docs/telemetry.md](docs/telemetry.md) and [PRIVACY.md](PRIVACY.md). Keys are
never written to the config. Report a security problem privately: [SECURITY.md](SECURITY.md).

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) and [AGENTS.md](AGENTS.md): they list the checks to run.

## License

[MIT](LICENSE).

<details>
<summary>Trademarks and model weights</summary>

Claude and Anthropic are trademarks of Anthropic. Codex, GPT and OpenAI are trademarks of OpenAI.
Gemini, Gemma and Antigravity are trademarks of Google. This project is not affiliated with or
endorsed by Anthropic, OpenAI or Google, nor by the makers of TypeSafe, OpenJev or Codiv.

The installer can download DiffusionGemma weights. They are not part of this project and have
their own license. The model cards of the two pinned builds
([mxfp4](https://huggingface.co/mlx-community/diffusiongemma-26B-A4B-it-mxfp4),
[4-bit](https://huggingface.co/mlx-community/diffusiongemma-26B-A4B-it-4bit)) state the license
as Apache 2.0 and link the [Gemma 4 license page](https://ai.google.dev/gemma/docs/gemma_4_license).
Read the model card before you use the weights.
</details>
