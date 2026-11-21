#!/usr/bin/env python3
"""Ratchet a project from one config file, without git and without a shell.

ratchet.json names the files the run may change, the command that measures the
score, the hard limits, and the knobs to tune. Commands run as argument lists,
never through a shell, and only the commands written in the config. A rollback
copies the files back from a snapshot; a file a step created is moved to the
trash folder, never deleted. Nothing outside the config's file list is written,
except the state folder .ratchet-safe/<name>/ next to the config.

    ratchet_safe.py init                 measure the start, take the first snapshot
    ratchet_safe.py try "<idea>"         score the edit, keep it or roll it back
    ratchet_safe.py tune --rounds 20     change one knob a round, adaptive steps
    ratchet_safe.py status               score, rounds, archive, stops
    ratchet_safe.py restore <round>      go back to an archived version
    ratchet_safe.py relock --why "..."   accept a changed config or locked file
"""

import argparse
import hashlib
import json
import math
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

NUMBER = re.compile(r"[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?")
PLATEAU = 5
DEFAULTS = {"locked": [], "score": None, "runs": 1, "min_gain": 0, "confidence": 0, "timeout": 600,
            "relative": False, "limits": [], "archive": 5, "max_rounds": None, "max_hours": None,
            "anneal": None, "knobs": []}


class Fail(Exception):
    pass


class Ratchet:
    def __init__(self, config_path):
        self.config_path = Path(config_path).resolve()
        if not self.config_path.is_file():
            raise Fail(f"No config at {self.config_path}. Write ratchet.json first (see the docstring of ratchet_safe.py).")
        self.root = self.config_path.parent
        cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
        missing = [key for key in ("name", "files", "measure", "direction") if key not in cfg]
        if missing:
            raise Fail(f"ratchet.json needs: {', '.join(missing)}")
        if cfg["direction"] not in ("max", "min"):
            raise Fail('"direction" is "max" or "min"')
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", cfg["name"]):
            raise Fail('"name" is short, lowercase, with dashes, like token-radar')
        self.cfg = {**DEFAULTS, **cfg}
        if self.cfg["confidence"] and self.cfg["runs"] < 2:
            raise Fail('"confidence" needs "runs" of 2 or more')
        for knob in self.cfg["knobs"]:
            if not self.allowed(knob["file"]):
                raise Fail(f'knob {knob["name"]}: {knob["file"]} is not in "files"')
        self.state_dir = self.root / ".ratchet-safe" / self.cfg["name"]

    # --- files -------------------------------------------------------------

    def files(self):
        """Files under the config's "files" patterns that exist now, as posix paths relative to the root."""
        found = set()
        for pattern in self.cfg["files"]:
            for path in self.root.glob(pattern):
                rel = path.relative_to(self.root).as_posix()
                if path.is_file() and not rel.startswith(".ratchet-safe/"):
                    found.add(rel)
        return sorted(found)

    def allowed(self, rel):
        return Path(rel).as_posix() in self.files()

    def digest(self, rels):
        return {rel: hashlib.sha256((self.root / rel).read_bytes()).hexdigest() for rel in rels}

    def fingerprint(self):
        digest = hashlib.sha256(self.config_path.read_bytes())
        for pattern in self.cfg["locked"]:
            paths = sorted(self.root.glob(pattern))
            if not paths:
                raise Fail(f"Locked path matches nothing: {pattern}")
            for path in paths:
                if path.is_file():
                    digest.update(path.relative_to(self.root).as_posix().encode() + path.read_bytes())
        return digest.hexdigest()

    def snapshot(self, name):
        """Copy every allowed file into snapshots/<name>, with a manifest of their hashes."""
        target = self.state_dir / "snapshots" / name
        shutil.rmtree(target, ignore_errors=True)
        rels = self.files()
        for rel in rels:
            (target / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.root / rel, target / rel)
        (target / "manifest.json").write_text(json.dumps(self.digest(rels), indent=1))
        return f"snapshots/{name}"

    def manifest(self, snap):
        return json.loads((self.state_dir / snap / "manifest.json").read_text())

    def changed(self, snap):
        return self.digest(self.files()) != self.manifest(snap)

    def rollback(self, snap):
        """Make the allowed files match the snapshot. A journal makes it finish even if it is cut off."""
        journal = self.state_dir / "restoring.json"
        trash = self.state_dir / "trash" / time.strftime("%Y%m%d-%H%M%S")
        journal.write_text(json.dumps({"to": snap, "trash": str(trash)}))
        self.finish_rollback()

    def finish_rollback(self):
        journal = self.state_dir / "restoring.json"
        if not journal.exists():
            return False
        plan = json.loads(journal.read_text())
        snap, trash, want = plan["to"], Path(plan["trash"]), self.manifest(plan["to"])
        for rel in self.files():
            if rel not in want:  # made by the step: keep it in the trash, never delete
                (trash / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(self.root / rel), str(trash / rel))
        for rel, sha in want.items():
            path = self.root / rel
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
                path.parent.mkdir(parents=True, exist_ok=True)
                temp = path.with_name(path.name + ".ratchet-tmp")
                shutil.copy2(self.state_dir / snap / rel, temp)
                os.replace(temp, path)
        journal.unlink()
        return True

    # --- state -------------------------------------------------------------

    def load(self):
        path = self.state_dir / "state.json"
        if not path.exists():
            raise Fail("No run yet. Run: ratchet_safe.py init")
        return json.loads(path.read_text())

    def save(self, state):
        (self.state_dir / "state.json").write_text(json.dumps(state, indent=1))

    def log(self, row):
        with (self.state_dir / "journal.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M:%S"), **row}) + "\n")

    def journal(self):
        path = self.state_dir / "journal.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line] if path.exists() else []

    # --- measuring ---------------------------------------------------------

    def run(self, argv, env):
        # shortcut: a timeout kills the command but not processes it started; kill those in the command if it matters.
        try:
            return subprocess.run(argv, cwd=self.root, capture_output=True, text=True, timeout=self.cfg["timeout"], env=env)
        except subprocess.TimeoutExpired:
            raise Fail(f"timed out after {self.cfg['timeout']}s: {argv}")
        except OSError as error:
            raise Fail(f"cannot run {argv}: {error}")

    @staticmethod
    def number(text, pattern):
        if pattern:
            matches = list(re.finditer(pattern, text))
            if not matches:
                raise Fail(f"output has no match for {pattern!r}")
            value = matches[-1].group(1) if matches[-1].re.groups else matches[-1].group(0)
        else:
            lines = text.strip().splitlines()
            value = lines[-1].strip() if lines else ""
        if not NUMBER.fullmatch(value.replace(",", "")):
            raise Fail(f"score {value!r} is not a number")
        return float(value.replace(",", ""))

    def measure(self, env):
        samples, out = [], []
        for _ in range(self.cfg["runs"]):
            result = self.run(self.cfg["measure"], env)
            out.append(result.stdout + result.stderr)
            if result.returncode:
                (self.state_dir / "last.txt").write_text("\n".join(out), encoding="utf-8")
                raise Fail(f"measure exited {result.returncode}")
            samples.append(self.number(result.stdout, self.cfg["score"]))
        (self.state_dir / "last.txt").write_text("\n".join(out), encoding="utf-8")
        return samples

    def broken_limit(self, env):
        """The first hard limit that fails, or None. A limit passes by exiting 0 and, if it has one, keeping its number in bounds."""
        for limit in self.cfg["limits"]:
            result = self.run(limit["run"], env)
            if result.returncode:
                return f'{limit["name"]}: exited {result.returncode}: {(result.stdout + result.stderr).strip()[-200:]}'
            if "max" in limit or "min" in limit:
                value = self.number(result.stdout, limit.get("score"))
                if "max" in limit and value > limit["max"] or "min" in limit and value < limit["min"]:
                    return f'{limit["name"]}: {value:g} is outside [{limit.get("min", "-inf")}, {limit.get("max", "inf")}]'
        return None

    def scored(self, env):
        """Measure and check the limits. Refuses a measure or limit that edits an allowed file."""
        before = self.digest(self.files())
        samples = self.measure(env)
        limit = self.broken_limit(env)
        if self.digest(self.files()) != before:
            raise Fail("the measure or a limit changed an allowed file, so the scored code is not what would be kept")
        return samples, limit

    def env(self, state):
        # the current version, unpacked, so a relative measure can play the new code against it (examples/chess/match.py reads it)
        return {**os.environ, "RATCHET_BEST": str(self.state_dir / state["current"]["snapshot"])}

    def gain(self, samples, base):
        """How much better the new samples are than the current version, in score units, higher is better."""
        sign = 1 if self.cfg["direction"] == "max" else -1
        new = statistics.mean(samples)
        return sign * (new if self.cfg["relative"] else new - base["score"])

    def significant(self, samples, base):
        level = self.cfg["confidence"]
        if not level:
            return True
        sign = 1 if self.cfg["direction"] == "max" else -1
        if self.cfg["relative"]:  # samples are gains over the current version: is their mean above 0?
            diff, se = sign * statistics.mean(samples), statistics.stdev(samples) / math.sqrt(len(samples))
        else:  # Welch: new samples against the current version's samples
            old = base["samples"]
            diff = sign * (statistics.mean(samples) - statistics.mean(old))
            se = math.sqrt(statistics.variance(samples) / len(samples) + statistics.variance(old) / len(old))
        return diff > 0 if se == 0 else diff / se > statistics.NormalDist().inv_cdf(level)

    # --- one round ---------------------------------------------------------

    def ready(self, state):
        if self.finish_rollback():
            print("Finished a rollback that was cut off.")
        if self.fingerprint() != state["fingerprint"]:
            raise Fail("The config or a locked file changed. Undo it, or if it is right: ratchet_safe.py relock --why '...'")
        over = []
        if self.cfg["max_rounds"] and state["round"] >= self.cfg["max_rounds"]:
            over.append(f'{state["round"]} of {self.cfg["max_rounds"]} rounds')
        if self.cfg["max_hours"] and (time.time() - state["started"]) / 3600 >= self.cfg["max_hours"]:
            over.append(f'{self.cfg["max_hours"]} hours')
        if over:
            raise Fail(f"Budget used: {' and '.join(over)}. Best: round {state['best']['round']}, score {state['best']['score']:g}.")

    def round(self, state, idea, knob=None):
        """Score the edit in the allowed files against the current version. Returns kept, accepted-worse, undone or broke."""
        current = state["current"]
        if not self.changed(current["snapshot"]):
            raise Fail("No change to try. Edit an allowed file first.")
        state["round"] += 1
        number = state["round"]
        row = {"round": number, "idea": idea, "before": current["score"], **({"knob": knob} if knob else {})}
        try:
            samples, limit = self.scored(self.env(state))
        except Fail as error:
            self.rollback(current["snapshot"])
            self.save(state)
            self.log({**row, "result": "broke", "why": str(error)})
            print(f"round {number} broke   {idea}\n{error}\nRolled back.")
            return "broke"
        gain = self.gain(samples, current)
        score = current["score"] + (1 if self.cfg["direction"] == "max" else -1) * gain if self.cfg["relative"] else statistics.mean(samples)
        row.update(after=score, samples=samples)
        if limit:
            self.rollback(current["snapshot"])
            result, why = "undone", f"limit broken: {limit}"
        elif gain > self.cfg["min_gain"] and self.significant(samples, current):
            result, why = "kept", None
        elif self.cfg["anneal"] and state["temperature"] > 0 and gain < 0 and \
                random.Random(f'{self.cfg["name"]}:{number}').random() < math.exp(gain / state["temperature"]):
            result, why = "accepted-worse", f"annealing at temperature {state['temperature']:g}"
        else:
            self.rollback(current["snapshot"])
            result, why = "undone", "no gain" if gain <= self.cfg["min_gain"] else "gain not significant"
        if result in ("kept", "accepted-worse"):
            snap = self.snapshot(f"r{number:04d}")
            state["current"] = {"score": score, "samples": samples, "round": number, "snapshot": snap}
            better = score > state["best"]["score"] if self.cfg["direction"] == "max" else score < state["best"]["score"]
            if better:
                state["best"] = dict(state["current"])
            self.prune(state)
        if self.cfg["anneal"]:
            state["temperature"] *= self.cfg["anneal"].get("cooling", 0.9)
        self.save(state)
        self.log({**row, "result": result, **({"why": why} if why else {})})
        print(f"round {number} {result:<8} {score:g} (was {current['score']:g}, best {state['best']['score']:g})  {idea}"
              + (f"\n{why}" if why else ""))
        return result

    def prune(self, state):
        """Keep the best "archive" snapshots by score, plus the current and best ones; drop older ones from the archive."""
        rows = [row for row in self.journal() if row.get("result") in ("kept", "accepted-worse", "baseline")]
        rows.append({"round": state["current"]["round"], "after": state["current"]["score"]})
        ranked = sorted({row["round"]: row.get("after", row.get("score")) for row in rows}.items(),
                        key=lambda item: item[1], reverse=self.cfg["direction"] == "max")
        keep = {f"r{number:04d}" for number, _ in ranked[:self.cfg["archive"]]}
        keep |= {Path(state["current"]["snapshot"]).name, Path(state["best"]["snapshot"]).name}
        for path in (self.state_dir / "snapshots").iterdir():
            if path.name not in keep:
                shutil.rmtree(path)  # only the tool's own archive copy, never a project file

    # --- commands ----------------------------------------------------------

    def init(self):
        if (self.state_dir / "state.json").exists():
            raise Fail(f"Run {self.cfg['name']} exists. Run: ratchet_safe.py status")
        if not self.files():
            raise Fail('"files" matches no file')
        self.state_dir.mkdir(parents=True, exist_ok=True)
        snap = self.snapshot("r0000")
        state = {"round": 0, "started": time.time(), "fingerprint": self.fingerprint(),
                 "temperature": (self.cfg["anneal"] or {}).get("temperature", 0), "knobs": {},
                 "current": {"score": 0.0, "samples": [], "round": 0, "snapshot": snap}}
        try:
            samples, limit = self.scored(self.env(state))
            if limit:
                raise Fail(f"A limit already fails before the run starts: {limit}")
        except Fail:
            self.rollback(snap)  # undo what the measure wrote; anything it made stays in the trash
            shutil.rmtree(self.state_dir / "snapshots")  # the tool's own half-made archive, nothing of the project
            raise
        score = 0.0 if self.cfg["relative"] else statistics.mean(samples)
        state["current"].update(score=score, samples=samples)
        state["best"] = dict(state["current"])
        self.save(state)
        self.log({"round": 0, "result": "baseline", "score": score, "samples": samples})
        spread = max(samples) - min(samples)
        print(f"Run {self.cfg['name']} started: {len(self.files())} files, score {score:g} ({self.cfg['direction']}).")
        if self.cfg["relative"]:
            print(f"Relative: the measure scored the code against itself at {statistics.mean(samples):g}. Expect about 0.")
        if len(samples) > 1 and spread > self.cfg["min_gain"]:
            print(f"Warning: the score moved {spread:g} between runs with no change. Set min_gain above it, or confidence.")
        if not self.cfg["limits"]:
            print("Warning: no limits. A kept round can break anything the measure does not see.")

    def try_(self, idea):
        state = self.load()
        self.ready(state)
        self.round(state, idea)

    def tune(self, rounds):
        """Change one knob a round. A kept step grows 1.5x in the same direction; a lost one turns around, then halves."""
        state = self.load()
        if not self.cfg["knobs"]:
            raise Fail('No "knobs" in ratchet.json')
        self.ready(state)
        if self.changed(state["current"]["snapshot"]):
            raise Fail("Tune starts from a clean tree: try or undo the current edit first.")
        for turn in range(rounds):
            try:
                self.ready(state)
            except Fail as error:
                print(error)
                break
            knob = self.cfg["knobs"][state["round"] % len(self.cfg["knobs"])]
            memory = state["knobs"].setdefault(knob["name"], {"step": knob["step"], "direction": 1, "turned": False})
            path = self.root / knob["file"]
            text = path.read_text(encoding="utf-8")
            match = re.search(knob["pattern"], text)
            if not match:
                raise Fail(f'knob {knob["name"]}: no match for {knob["pattern"]!r} in {knob["file"]}')
            old = float(match.group(1))
            whole = "." not in match.group(1)
            new = min(knob.get("max", math.inf), max(knob.get("min", -math.inf), old + memory["direction"] * memory["step"]))
            new = round(new) if whole else round(new, 6)
            if new == old:  # at a bound: turn around
                memory.update(direction=-memory["direction"], turned=False)
                self.save(state)
                continue
            shown = str(int(new)) if whole else repr(new)
            path.write_text(text[:match.start(1)] + shown + text[match.end(1):], encoding="utf-8")
            result = self.round(state, f'knob {knob["name"]} {match.group(1)} -> {shown}',
                                {"name": knob["name"], "from": old, "to": new, "step": memory["step"]})
            if result in ("kept", "accepted-worse"):
                memory.update(step=memory["step"] * 1.5, turned=False)
            elif memory["turned"]:
                memory.update(step=max(knob.get("min_step", 0), memory["step"] / 2), direction=-memory["direction"], turned=False)
            else:
                memory.update(direction=-memory["direction"], turned=True)
            if whole:
                memory["step"] = max(1, round(memory["step"]))
            self.save(state)
        self.status()

    def status(self):
        state = self.load()
        rows = [row for row in self.journal() if "result" in row and row["result"] != "baseline"]
        kept = [row for row in rows if row["result"] == "kept"]
        since = state["round"] - max([row["round"] for row in kept], default=0)
        hours = (time.time() - state["started"]) / 3600
        print(f"Run {self.cfg['name']}: {state['round']} rounds, {len(kept)} kept, {hours:.1f} hours.")
        print(f"Current: round {state['current']['round']}, score {state['current']['score']:g}. "
              f"Best: round {state['best']['round']}, score {state['best']['score']:g}.")
        if self.cfg["anneal"]:
            print(f"Temperature {state['temperature']:g}.")
        print("Archive (restore with: ratchet_safe.py restore <round>):")
        for path in sorted((self.state_dir / "snapshots").iterdir()):
            number = int(path.name[1:])
            score = next((row.get("after", row.get("score")) for row in self.journal() if row.get("round") == number
                          and row.get("result") in ("kept", "accepted-worse", "baseline")), None)
            idea = next((row.get("idea", "start") for row in self.journal() if row.get("round") == number), "start")
            print(f"  round {number:>4}  score {score if score is None else f'{score:g}':>10}  {idea}")
        for row in rows[-8:]:
            print(f"  {row['round']:>4} {row['result']:<14} {row.get('after', '-')!s:>10}  {row.get('idea', '')}"
                  + (f"  [{row['why']}]" if row.get("why") else ""))
        if self.finish_rollback():
            print("Finished a rollback that was cut off.")
        if since >= PLATEAU:
            print(f"PLATEAU: {since} rounds with no gain. Rethink the idea, the measure, or try annealing or a restore.")

    def restore(self, number):
        state = self.load()
        self.finish_rollback()
        snap = f"snapshots/r{number:04d}"
        if not (self.state_dir / snap).is_dir():
            raise Fail(f"Round {number} is not in the archive. Run: ratchet_safe.py status")
        row = next(row for row in self.journal() if row.get("round") == number
                   and row.get("result") in ("kept", "accepted-worse", "baseline"))
        self.rollback(snap)  # files the current version has that the old one lacks go to the trash
        score = row.get("after", row.get("score"))
        state["current"] = {"score": score, "samples": row.get("samples", []), "round": number, "snapshot": snap}
        self.save(state)
        self.log({"round": state["round"], "result": "restored", "to": number, "after": score})
        print(f"Restored round {number} (score {score:g}). The run goes on from it.")

    def relock(self, why):
        state = self.load()
        self.finish_rollback()
        if self.changed(state["current"]["snapshot"]):
            raise Fail("Relock accepts a changed config or locked file only. Try or undo the edit in the allowed files first.")
        try:
            samples, limit = self.scored(self.env(state))
        except Fail as error:
            self.rollback(state["current"]["snapshot"])
            raise Fail(f"Not relocked: {error}")
        if limit:
            raise Fail(f"Not relocked, a limit fails: {limit}")
        score = state["current"]["score"] + statistics.mean(samples) if self.cfg["relative"] else statistics.mean(samples)
        state["fingerprint"] = self.fingerprint()
        state["current"].update(score=score, samples=samples)
        if state["best"]["round"] == state["current"]["round"]:
            state["best"] = dict(state["current"])
        self.save(state)
        self.log({"round": state["round"], "result": "relocked", "why": why, "after": score})
        print(f"Relocked. Current score {score:g}, measured with the changed config.")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ratchet_safe.py", description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="ratchet.json", help="the project's ratchet.json (default: ./ratchet.json)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    attempt = sub.add_parser("try")
    attempt.add_argument("idea")
    tune = sub.add_parser("tune")
    tune.add_argument("--rounds", type=int, default=10)
    sub.add_parser("status")
    back = sub.add_parser("restore")
    back.add_argument("round", type=int)
    relock = sub.add_parser("relock")
    relock.add_argument("--why", required=True)
    args = parser.parse_args(argv)
    try:
        tool = Ratchet(args.config)
        {"init": tool.init, "try": lambda: tool.try_(args.idea), "tune": lambda: tool.tune(args.rounds),
         "status": tool.status, "restore": lambda: tool.restore(args.round),
         "relock": lambda: tool.relock(args.why)}[args.command]()
    except (Fail, json.JSONDecodeError, KeyError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
