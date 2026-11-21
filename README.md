<div align="center">

# Ratchet

**Your coding agent says "done". Ratchet makes it prove it.**

Give the agent a goal and a command that scores it. The agent works in small steps.
Every step that improves the score is committed. Every other step is undone.
A step that edits the check is refused.

[![tests](https://github.com/imansetia/ratchet/actions/workflows/test.yml/badge.svg)](https://github.com/imansetia/ratchet/actions/workflows/test.yml)
![python](https://img.shields.io/badge/python-3.9%2B-blue?style=flat-square)
![deps](https://img.shields.io/badge/dependencies-0-brightgreen?style=flat-square)
![license](https://img.shields.io/badge/license-MIT-green?style=flat-square)

**[Install](#install) · [How it works](#how-it-works) · [Any goal](#any-goal-is-a-number) · [Real runs](#real-runs) · [Chess example](#example-a-4-kb-chess-engine) · [Why not just ask the agent?](#why-not-just-ask-the-agent)**

<img src="assets/demo.svg" alt="A ratchet run: the score goes 4 to 0, a step with no gain is undone, a step that breaks an old feature is caught, and an attempt to edit the test is blocked" width="860">

<sub>Output of <a href="examples/demo.sh"><code>examples/demo.sh</code></a>, with the commands shortened. Run it yourself.</sub>

</div>

## The problem

You ask an agent to fix the 12 bugs from an audit. An hour later it says "all fixed". Then you find out:

- 3 were "fixed" by changing what the test expects.
- One fix broke a feature that no one asked it to touch.
- Halfway through, its context was compacted, and it forgot what it already tried. It tried those ideas again.
- You can't tell which change fixed what, because it is all one big diff.

The agent was not lying. It had no score, no memory on disk, and nothing to stop it from grading its own work.

## The fix

Ratchet is a skill for agents and a single Python file that keeps the score. The agent changes code. The script decides.

```
ratchet.py try "cache the parser"
```

That one command does all of this:

1. Checks that no locked file changed (the tests, the benchmark, the fixtures). If one did, it refuses.
2. Runs your check, all of your checks in parallel, and reads the score.
3. **No gain?** It resets the tree right away and skips the guards, so a slow test suite only runs for steps that could be kept.
4. Runs your guards: the old tests, typecheck, lint. All must still pass.
5. **Better and safe?** It commits the step, in every repo the run touches. It commits exactly the code that was scored.
6. **A guard failed?** It resets the tree, in every repo. The bad idea never lands.
7. Writes the step to a log on disk, with the full output in `last.txt`.

The branch only ever holds proven steps. One commit per win, with the idea as the message.

"Exactly the code that was scored" rests on checks the list above leaves out. In [`ratchet.py`](skills/ratchet/scripts/ratchet.py), `cmd_try()` refuses to start off the run branch, past a spent budget, or with a file over 10 MB, and `scored_step()` throws the step away when the check or a guard moves `HEAD` (a stray commit or branch switch) or edits a file (`prettier --write`, say). Once a kept step meets the bar, it also runs the holdout.

## Install

**Claude Code** (plugin):

```
/plugin marketplace add imansetia/ratchet
/plugin install ratchet@ratchet
```

**Any agent that reads skills** (Claude Code, Codex, and others that use `SKILL.md`):

```bash
git clone https://github.com/imansetia/ratchet.git
mkdir -p ~/.claude/skills && cp -R ratchet/skills/ratchet ~/.claude/skills/   # Claude Code
mkdir -p ~/.codex/skills && cp -R ratchet/skills/ratchet ~/.codex/skills/     # Codex
```

Then just ask:

```
/ratchet make the test suite 2x faster
/ratchet fix every finding from the billing audit, backend and frontend
/ratchet keep going until every test passes
```

With the plugin install, the command is `/ratchet:ratchet`. In Codex, name the skill in your prompt.

The agent builds the check and starts the run. For a big goal, it first shows you a one-screen plan (the "card") and waits for you to say **go**. A small goal starts at once.

Needs Python 3.9+ and git, on Linux, macOS or Windows. Nothing else. No packages, no server, no account.

**Update.** Claude Code does not update a plugin from this marketplace by itself. In your shell, run `claude plugin marketplace update ratchet`, then `claude plugin update ratchet@ratchet`, then restart Claude Code. To get new versions on their own, open `/plugin`, go to **Marketplaces**, pick **ratchet**, and select **Enable auto-update**. With the copy install, `git pull` the clone and copy `skills/ratchet` again. A run you started on an older version carries on after the update.

## How it works

<img src="assets/how-it-works.svg" alt="How Ratchet works: the agent writes a check that prints a number, ratchet.py init locks it, then each small change goes through ratchet.py try. A better score with passing guards is committed. Anything else is undone. It stops at the bar or when gains stop, with a report of measured numbers." width="860">

The agent never writes a score itself. It never decides that a step "basically" passed. The script measures, and the log on disk is the truth.

## Any goal is a number

If you can write a command that tells you how close you are, you can ratchet it.

| Goal | The check prints |
| --- | --- |
| Fix a bug, build a feature | Failing tests written from the spec |
| Audit, "make billing stable" | Failing tests, one per finding. New finding? Add a test, `relock` |
| Faster | Milliseconds, or better, a count of the work (queries, round trips) |
| Smaller | Bytes of the bundle or the image |
| Port or clone a tool | Outputs that match the real tool, byte for byte |

No wrapper scripts needed. Point `--score` at any test runner's output:

```bash
ratchet.py init billing-audit --goal "every billing finding fixed" \
  --check "pytest tests/billing -q" \
  --check "cd ../web && npx vitest run billing" \
  --score '(\d+) failed' --direction min --target 0 \
  --repo ../web --guard "pytest tests/legacy -q" \
  --lock tests/billing --lock ../web/src/billing/__tests__
```

Two repos, two test suites in parallel, one score. Patterns for pytest, vitest, jest, rspec, unittest, node, cargo, and go are in [`references/checks.md`](skills/ratchet/references/checks.md).

## What it catches

All of these happen in the demo above:

| The agent... | Without Ratchet | With Ratchet |
| --- | --- | --- |
| tries an idea that makes it worse | stays in the diff unless someone notices | `step 2 undone`, tree reset |
| fixes 2 bugs and breaks an old feature | ships, found later | `guard failed: test_old`, undone |
| edits the test so it passes | looks like a win | `Locked files changed`, refused |
| makes a real fix | mixed into one big diff | `step 4 kept`, its own commit |

And over a long run:

| | Without | With |
| --- | --- | --- |
| Context compacted, session crashed | Starts over, repeats ideas | `ratchet.py status` shows the score, trail, and notes. `last.txt` holds the check output |
| Noisy benchmark | A lucky run counts as a win | `--runs 3 --paired --min-gain 3%` cut lucky wins |
| Overfitting to the test cases | Invisible | A holdout check the agent never sees |
| Stuck | Keeps trying the same thing | `PLATEAU` after 5 flat steps, forces a blocker review |
| "Is it done?" | The agent's opinion | `BAR REACHED: 0 meets 0` |
| Next time, same kind of goal | Build the check again | Saved as a kit, `ratchet.py reuse` |

## Real runs

| Goal | Result |
| --- | --- |
| The demo in this README | 4 → **0**, 1 bad idea undone, 1 regression caught, 1 cheat blocked |
| A 4 KB Python chess engine, scored by games against its own best version | **+70.4 Elo** kept (qsearch pruning, proven by an SPRT over 190 games). A step that cost 34.9 Elo was undone, and one worth +20 that the SPRT could not prove was not kept |

The value grows with the size of the goal: the more steps, the more there is to undo, guard, and remember.

## Why not just ask the agent?

"I can tell my agent to run the tests after each change."

You can. Here is what you still don't get:

- **Undo is automatic and complete.** A step that doesn't win is reset in every repo, including new files. Nothing half-done is left behind.
- **The check is locked.** The script hashes the test files and refuses to score a step that changed them. A weakened test can't sneak in as a win.
- **Guards protect what you didn't ask about.** The score only measures the goal. Guards make sure the rest still works.
- **State lives on disk, not in context.** The card, the log, notes, and the last output survive compaction, crashes, and new sessions.
- **Every win is a separate commit.** You review 19 small commits with clear messages, not one mystery diff.
- **It knows when to stop.** At the bar, at a plateau, or when the holdout disagrees with the score. Not when the agent feels done.

## Commands

| Command | Does |
| --- | --- |
| `init <name> --goal --check --direction min\|max` | Baseline, branch, lock, kit |
| `try "<idea>" [--fix]` | Score the change, keep or undo it |
| `status` | Score, trail, last steps, PLATEAU or STUCK |
| `relock [name] --why "..."` | Accept a changed check (a new finding, a better test) |
| `holdout --why "..."` | Run the hidden cases |
| `raise <bar> --why "..."` | Set a harder bar after reaching this one |
| `review "<found>"` | Log a blocker review |
| `budget`, `drop`, `list`, `save`, `kits`, `reuse` | Limits, start over, and reusable check kits |

Useful `init` options: `--repo` (more repos), `--check` (repeat, runs in parallel), `--score '<regex>'`, `--guard`, `--lock`, `--target 0` or `--target 2x`, `--runs 3 --paired` for noisy timers, `--holdout`, `--max-hours` (soft unless `--hard`).

The full guide for the agent is [`skills/ratchet/SKILL.md`](skills/ratchet/SKILL.md).

## Safety

- Each run works on its own branch, `ratchet/<name>`. Your branch is not touched.
- An undo resets the run branch and deletes untracked files that git does not ignore. If you work in the same checkout at the same time, start the run in a separate worktree.
- `drop` goes back to your branch and keeps the old run on a renamed branch.
- Only one command that changes a run works at a time in a checkout. An interrupted command that is still running blocks the next one, so two runs never score at once.
- `init` and `try` refuse to commit a file over 10 MB.
- A kept step is exactly the code that was scored. If the check or a guard edits a file, like `prettier --write`, the step is refused. New files they write, like reports, are never committed, and deleted unless git ignores them.
- The lock catches mistakes, not a determined cheat. An agent with a shell can edit anything, so review the branch before you merge it.
- Locks hash every file name, but not the content of files git ignores, so caches like `.pyc` don't trip them. Don't lock data that git ignores. Put it under `.ratchet/<name>/`, where content is always hashed.
- Run only repos you trust. The check and the guards are shell commands, and the run state in `.ratchet/` is read as-is.
- Nothing is sent anywhere, and no AI model is called: every score comes from a command you wrote.

## Try it

```bash
git clone https://github.com/imansetia/ratchet.git && bash ratchet/examples/demo.sh
```

It builds a tiny shop in a temp folder, does a full run, and deletes it.

## Example: a 4 KB chess engine

`examples/chess/` holds the check and guard used to run a chess engine, and shows two options made for goals that only a head-to-head can score:

- `--relative`: the check scores the new code against the best commit, unpacked at `$RATCHET_BEST`. The score is the sum of kept gains.
- `examples/chess/match.py`: new engine vs best engine, paired games on random openings, SPRT early stop. Prints the Elo gain only when the SPRT proves it. `--nodes N` sends `go nodes N` for fast games.
- `examples/chess/guard.py`: size cap (also after packing with `pack.py`), legal moves, move time, same moves on a rerun, optional stdlib-only.

```bash
ratchet.py init engine --goal "stronger 4 KB engine" --direction max --relative --target 300   --check "python examples/chess/match.py main.py --stdlib-only --nodes 2000"   --guard "python examples/chess/guard.py main.py --max-bytes 4096 --packed --stdlib-only"
```

The example needs `python-chess` for the referee (`tests/test_chess.py` skips without it). Engines speak `position startpos moves ...` / `go` / `bestmove ...`.

## ratchet_safe.py: one config file, no git, no shell

`skills/ratchet/scripts/ratchet_safe.py` runs a project from `ratchet.json` next to it. Pick it over `ratchet.py` when the run must not use git or a shell:

- Commands are argument lists from the config only, never a shell string.
- Rollback copies the allowed files back from a snapshot. A file a round made goes to `.ratchet-safe/<name>/trash/`, never deleted. Nothing outside `"files"` is written, apart from `.ratchet-safe/`.
- A rollback writes a journal first, so one cut off mid-way finishes on the next command.

```json
{
  "name": "dashboard",
  "files": ["main.ts", "dashboard/**/*"],
  "locked": ["gates.mjs", "score.mjs"],
  "measure": ["node", "score.mjs"],
  "score": "score=(\\S+)",
  "direction": "max",
  "runs": 3, "min_gain": 2, "confidence": 0.9, "timeout": 600,
  "limits": [
    {"name": "seven-gates", "run": ["node", "gates.mjs"]},
    {"name": "deterministic", "run": ["node", "twice-same.mjs"]},
    {"name": "source-size", "run": ["node", "size.mjs"], "score": "(\\d+) bytes", "max": 64000}
  ],
  "archive": 5,
  "max_rounds": 60, "max_hours": 8,
  "anneal": {"temperature": 3, "cooling": 0.9},
  "knobs": [{"name": "growth-weight", "file": "main.ts", "pattern": "GROWTH_W = ([\\d.]+)", "step": 0.1, "min": 0, "max": 2}]
}
```

| Key | Meaning |
| --- | --- |
| `files` | Globs the run may change, snapshot and restore (use `dir/**/*` for a tree) |
| `locked` | Files no round may change (the gates, the scorer). The config itself is always locked |
| `measure`, `score`, `direction` | The command, the regex for the number in its stdout (or the last line), and `max` or `min` |
| `runs`, `min_gain`, `confidence` | Repeat the measure; a gain must beat `min_gain`, and with `confidence` pass a one-sided test (Welch, or against 0 when `relative`) |
| `relative` | The measure prints the gain over the current version, unpacked at `$RATCHET_BEST` (examples/chess/match.py reads it) |
| `limits` | Hard limits: each must exit 0, and with `max`/`min` keep its number in bounds. A broken limit rolls back a better score |
| `archive` | How many best versions to keep, plus the current and the best |
| `max_rounds`, `max_hours` | Stop and print the best when spent |
| `anneal` | Accept a worse round with probability exp(gain / temperature), then cool. `best` never moves back |
| `knobs` | Numbers `tune` changes one a round: a kept step grows 1.5x, a lost one turns around, then halves |

```bash
ratchet_safe.py init                 # measure the start, first snapshot
ratchet_safe.py try "cache the parser"
ratchet_safe.py tune --rounds 20     # knobs only, no agent needed
ratchet_safe.py status               # score, archive, PLATEAU
ratchet_safe.py restore 7            # back to round 7; the run goes on from it
ratchet_safe.py relock --why "added a gate"   # after editing ratchet.json or a locked file
```

Every round lands in `.ratchet-safe/<name>/journal.jsonl`: the idea or knob, the score before and after, the samples, kept / undone / broke / accepted-worse, and why.

## Development

```bash
python3 tests/test_ratchet.py        # 43 tests: real git repos in temp folders
python3 tests/test_ratchet_safe.py   # 12 tests: ratchet_safe.py
python3 tests/test_chess.py          # 9 tests: the chess example (needs python-chess)
```

## License and credit

MIT. Ratchet started as a fork of [Hill-Climb](https://github.com/Bil0000/Hill-Climb) by Bil0000, also MIT; its copyright notice is kept in `LICENSE`.
