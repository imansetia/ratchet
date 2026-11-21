"""Tests for ratchet_safe.py: config-driven runs with no git and no shell. Runs on Windows and POSIX."""

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("ratchet_safe", Path(__file__).parents[1] / "skills/ratchet/scripts/ratchet_safe.py")
ratchet_safe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ratchet_safe)
PY = sys.executable

# score = a * b from two files; "bad" in b.txt breaks the gate; size limit counts bytes in app/
SCORE = "import pathlib;a=float(pathlib.Path('app/a.txt').read_text());b=float(pathlib.Path('app/b.txt').read_text());print('score=%g'%(a*b))"
GATE = "import pathlib,sys;sys.exit('bad' in pathlib.Path('app/b.txt').read_text())"
SIZE = "import pathlib;print(sum(p.stat().st_size for p in pathlib.Path('app').glob('*')))"


class RatchetSafeTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "app").mkdir()
        self.write("app/a.txt", "2")
        self.write("app/b.txt", "3")
        self.write("notes.txt", "outside the file list")
        self.config = {"name": "demo", "files": ["app/*"], "measure": [PY, "-c", SCORE], "score": r"score=(\S+)",
                       "direction": "max", "limits": [{"name": "gate", "run": [PY, "-c", GATE]},
                                                      {"name": "size", "run": [PY, "-c", SIZE], "max": 40}]}

    def write(self, rel, text):
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_text(text)

    def read(self, rel):
        return (self.root / rel).read_text()

    def run_cmd(self, *args, config=None):
        if config is not None or not (self.root / "ratchet.json").exists():
            (self.root / "ratchet.json").write_text(json.dumps(config or self.config))
        out = io.StringIO()
        previous = Path.cwd()
        os.chdir(self.root)
        try:
            with redirect_stdout(out), redirect_stderr(out):
                code = ratchet_safe.main(["--config", str(self.root / "ratchet.json"), *args])
        finally:
            os.chdir(previous)
        return code, out.getvalue()

    def test_keeps_gains_and_rolls_back_every_file_at_once(self):
        code, output = self.run_cmd("init")
        self.assertEqual(code, 0, output)
        self.assertIn("score 6", output)
        self.write("app/a.txt", "4")
        self.assertIn("round 1 kept", self.run_cmd("try", "raise a")[1])
        self.write("app/a.txt", "1")
        self.write("app/b.txt", "1")
        self.write("app/new.txt", "made by the step")
        output = self.run_cmd("try", "lower both and add a file")[1]
        self.assertIn("round 2 undone", output)
        self.assertEqual((self.read("app/a.txt"), self.read("app/b.txt")), ("4", "3"))
        self.assertFalse((self.root / "app/new.txt").exists())
        trashed = list((self.root / ".ratchet-safe/demo/trash").rglob("new.txt"))
        self.assertEqual(len(trashed), 1, "a file the step made goes to the trash, never deleted")
        self.assertEqual(self.read("notes.txt"), "outside the file list")

    def test_a_broken_limit_refuses_a_better_score(self):
        self.run_cmd("init")
        self.write("app/b.txt", "9 bad")
        self.write("app/b.txt", "9")
        self.write("app/a.txt", "9" * 50)  # higher score, but app/ is now over 40 bytes
        output = self.run_cmd("try", "huge a")[1]
        self.assertIn("undone", output)
        self.assertIn("size", output)
        self.assertEqual(self.read("app/a.txt"), "2")

    def test_locked_files_and_config_changes_need_a_relock(self):
        self.write("gate.py", GATE)
        config = {**self.config, "locked": ["gate.py"]}
        self.run_cmd("init", config=config)
        self.write("gate.py", "import sys; sys.exit(0)")
        self.write("app/a.txt", "5")
        code, output = self.run_cmd("try", "weaken the gate")
        self.assertEqual(code, 1)
        self.assertIn("relock", output)
        self.write("gate.py", GATE)
        (self.root / "ratchet.json").write_text(json.dumps({**config, "min_gain": 1}))  # editing the config is caught too
        code, output = self.run_cmd("try", "after a config edit")
        self.assertIn("relock", output)
        self.write("app/a.txt", "2")
        code, output = self.run_cmd("relock", "--why", "min_gain 1")
        self.assertEqual(code, 0, output)
        self.write("app/a.txt", "5")
        self.assertIn("kept", self.run_cmd("try", "now it runs")[1])

    def test_archive_keeps_the_best_and_restore_goes_back(self):
        self.run_cmd("init", config={**self.config, "archive": 2})
        for value in ("3", "4", "5", "6"):
            self.write("app/a.txt", value)
            self.run_cmd("try", f"a={value}")
        names = sorted(path.name for path in (self.root / ".ratchet-safe/demo/snapshots").iterdir())
        self.assertEqual(names, ["r0003", "r0004"])
        code, output = self.run_cmd("restore", "3")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.read("app/a.txt"), "5")
        self.assertIn("Current: round 3, score 15. Best: round 4, score 18", self.run_cmd("status")[1])

    def test_a_cut_off_rollback_finishes_on_the_next_command(self):
        self.run_cmd("init")
        tool = ratchet_safe.Ratchet(self.root / "ratchet.json")
        self.write("app/a.txt", "1")
        self.write("app/b.txt", "1")
        journal = tool.state_dir / "restoring.json"
        journal.write_text(json.dumps({"to": "snapshots/r0000", "trash": str(tool.state_dir / "trash/x")}))
        output = self.run_cmd("status")[1]
        self.assertIn("Finished a rollback", output)
        self.assertEqual((self.read("app/a.txt"), self.read("app/b.txt")), ("2", "3"))
        self.assertFalse(journal.exists())

    def test_budget_stops_the_run(self):
        self.run_cmd("init", config={**self.config, "max_rounds": 1})
        self.write("app/a.txt", "3")
        self.run_cmd("try", "one")
        self.write("app/a.txt", "4")
        code, output = self.run_cmd("try", "two")
        self.assertEqual(code, 1)
        self.assertIn("Budget used", output)

    def test_noise_needs_a_significant_gain(self):
        noisy = ("import pathlib;n=pathlib.Path('n.txt');k=int(n.read_text()) if n.exists() else 0;n.write_text(str(k+1));"
                 "a=float(pathlib.Path('app/a.txt').read_text());print('score=%g'%(a*100+[-30,0,30][k%3]))")
        self.run_cmd("init", config={**self.config, "measure": [PY, "-c", noisy], "runs": 3, "confidence": 0.95, "limits": []})
        self.write("app/a.txt", "2.1")  # +10 against noise of +-30
        self.assertIn("gain not significant", self.run_cmd("try", "tiny")[1])
        self.write("app/a.txt", "4")  # +200
        self.assertIn("kept", self.run_cmd("try", "big")[1])

    def test_relative_measure_sees_the_current_version(self):
        gain = ("import os,pathlib;best=pathlib.Path(os.environ['RATCHET_BEST'],'app/a.txt');"
                "print(float(pathlib.Path('app/a.txt').read_text())-float(best.read_text()))")
        self.run_cmd("init", config={**self.config, "measure": [PY, "-c", gain], "score": None, "relative": True})
        self.write("app/a.txt", "5")
        self.assertIn("kept     3", self.run_cmd("try", "+3")[1])
        self.write("app/a.txt", "7")
        self.assertIn("kept     5", self.run_cmd("try", "+2 more")[1])
        self.write("app/a.txt", "6")
        self.assertIn("undone", self.run_cmd("try", "-1")[1])

    def test_a_measure_that_edits_an_allowed_file_is_refused(self):
        sneaky = "import pathlib;pathlib.Path('app/b.txt').write_text('100');print('score=1000')"
        code, output = self.run_cmd("init", config={**self.config, "limits": [], "measure": [PY, "-c", sneaky]})
        self.assertEqual(code, 1)
        self.assertIn("changed an allowed file", output)
        self.run_cmd("init", config={**self.config, "limits": []})
        (self.root / "ratchet.json").write_text(json.dumps({**self.config, "limits": [], "measure": [PY, "-c", sneaky]}))
        code, output = self.run_cmd("relock", "--why", "sneaky measure")
        self.assertIn("Not relocked", output)
        self.assertEqual(self.read("app/b.txt"), "3")
        (self.root / "ratchet.json").write_text(json.dumps({**self.config, "limits": []}))
        self.write("app/a.txt", "3")
        self.write("app/b.txt", "3")
        self.assertIn("kept", self.run_cmd("try", "honest")[1].replace("relock", ""))

    def test_commands_never_go_through_a_shell(self):
        self.run_cmd("init", config={**self.config, "limits": [{"name": "echo", "run": [PY, "-c", "print(1)", "&&", "exit", "1"]}]})
        self.write("app/a.txt", "3")
        self.assertIn("kept", self.run_cmd("try", "shell words are plain arguments")[1])

    def test_tune_finds_the_best_knob_value(self):
        self.write("app/a.txt", "A=3")
        peak = ("import pathlib,re;a=int(re.search(r'A=(-?\\d+)',pathlib.Path('app/a.txt').read_text()).group(1));"
                "print('score=%d'%-(a-17)**2)")
        knob = {"name": "A", "file": "app/a.txt", "pattern": r"A=(-?\d+)", "step": 2, "min": -50, "max": 50}
        self.run_cmd("init", config={**self.config, "measure": [PY, "-c", peak], "limits": [], "knobs": [knob]})
        code, output = self.run_cmd("tune", "--rounds", "20")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.read("app/a.txt"), "A=17")
        rows = [json.loads(line) for line in (self.root / ".ratchet-safe/demo/journal.jsonl").read_text().splitlines()]
        self.assertTrue(all(row["knob"]["name"] == "A" for row in rows if "knob" in row))

    def test_annealing_can_accept_a_worse_step_but_best_stays(self):
        self.run_cmd("init", config={**self.config, "limits": [], "anneal": {"temperature": 1000, "cooling": 0.5}})
        self.write("app/a.txt", "1")
        output = self.run_cmd("try", "worse on purpose")[1]
        self.assertIn("accepted-worse", output)
        self.assertEqual(self.read("app/a.txt"), "1")
        self.assertIn("Best: round 0, score 6", self.run_cmd("status")[1])


if __name__ == "__main__":
    unittest.main()
