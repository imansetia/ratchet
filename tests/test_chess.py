"""Tests for the chess arena (match.py, guard.py) and a --relative run that uses them.

Needs python-chess; skips without it. Runs on Windows and POSIX.
"""

import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

try:
    import chess  # noqa: F401
except ImportError:
    chess = None

ROOT = Path(__file__).resolve().parents[1]
ARENA = ROOT / "examples/chess"
ENGINE = (Path(__file__).parent / "chess_engine_fixture.py").read_text()
sys.dont_write_bytecode = True


def engine(path, style):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(ENGINE.replace('STYLE = "greedy"', f'STYLE = "{style}"'))
    return path


def tool(name, *args, env=None):
    result = subprocess.run([sys.executable, str(ARENA / name), *map(str, args)], capture_output=True, text=True,
                            env={**os.environ, **(env or {})})
    return result.returncode, result.stdout + result.stderr


@unittest.skipIf(chess is None, "needs python-chess")
class ArenaTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def match(self, new, old, *extra):
        engine(self.folder / "new/main.py", new)
        engine(self.folder / "best/main.py", old)
        code, output = tool("match.py", self.folder / "new/main.py", "--old", self.folder / "best/main.py",
                            "--games", 60, "--seed", 7, *extra)
        self.assertEqual(code, 0, output)
        return float(output.splitlines()[-1]), output

    def test_sprt_proves_a_better_engine_and_refuses_a_worse_one(self):
        score, output = self.match("greedy", "random")
        self.assertGreater(score, 0, output)
        self.assertIn("H1 accepted", output)
        score, output = self.match("random", "greedy")
        self.assertLessEqual(score, 0, output)
        self.assertNotIn("H1 accepted", output)

    def test_sprt_accepts_a_clean_sweep(self):
        spec = importlib.util.spec_from_file_location("match", ARENA / "match.py")
        match = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(match)
        self.assertLess(match.llr(2, 0, 0, 0, 20), 2.94)  # two wins prove nothing yet
        self.assertGreater(match.llr(8, 0, 0, 0, 20), 2.94)
        self.assertLessEqual(match.llr(0, 8, 0, 0, 20), 0)  # all draws: never better
        self.assertEqual(match.score(45, "H1 accepted: better", 30), 45)
        self.assertEqual(match.score(12, "inconclusive", 30), 0)  # not proven, so no win
        self.assertEqual(match.score(-12, "inconclusive", 30), 0)  # about equal, so --fix can keep it
        self.assertEqual(match.score(-80, "H0 accepted: not better", 30), -80)

    def test_packed_file_runs_the_same_code(self):
        import hashlib
        import random
        sys.path.insert(0, str(ARENA))
        from pack import pack
        rng = random.Random(5)
        for _ in range(20):  # random payloads put every awkward byte (\0, \\, ', \r, \n, digits) in the stream
            text = "".join(rng.choice("ab\\'\"\n\r\0019x{}") for _ in range(rng.randrange(50, 3000)))
            source = f"import hashlib;print(hashlib.sha256({text!r}.encode()).hexdigest())\n"
            path = self.folder / "packed.py"
            path.write_bytes(pack(source))
            result = subprocess.run([sys.executable, "-I", "-S", str(path)], capture_output=True, text=True)
            self.assertEqual(result.stdout.strip(), hashlib.sha256(text.encode()).hexdigest(), result.stderr)

    def test_guard_holds_the_packed_size(self):
        big = engine(self.folder / "big.py", "random")
        big.write_text(big.read_text() + "#" + "x" * 5000 + "\n")  # 5 KB of source that packs small
        code, output = tool("guard.py", big, "--max-bytes", 4096, "--packed", "--positions", 1)
        self.assertEqual(code, 0, output)
        self.assertIn("packed", output)
        code, output = tool("guard.py", big, "--max-bytes", 4096, "--positions", 1)
        self.assertIn("over 4096", output)

    def test_nodes_budget_reaches_the_engine(self):
        sys.path.insert(0, str(ARENA))
        from match import Engine, command
        player = Engine(command(str(engine(self.folder / "nodes.py", "nodes"))))
        try:
            self.assertEqual(player.move([], 5, nodes=500)[0], "a2a3")
            self.assertEqual(player.move([], 5)[0], "h2h4")
        finally:
            player.close()

    def test_an_engine_that_breaks_forfeits(self):
        score, output = self.match("illegal", "random", "--games", 10)
        self.assertLess(score, 0)
        self.assertIn("new forfeits", output)
        self.assertNotIn("new forfeits 0", output)

    def test_match_needs_an_old_engine(self):
        code, output = tool("match.py", engine(self.folder / "main.py", "greedy"), env={"RATCHET_BEST": ""})
        self.assertNotEqual(code, 0)
        self.assertIn("No old engine", output)

    def test_guard(self):
        good = engine(self.folder / "good.py", "random")
        code, output = tool("guard.py", good, "--max-bytes", 4096)
        self.assertEqual(code, 0, output)
        self.assertIn("guard ok", output)
        cases = [
            (good, ["--max-bytes", 100], "over 100"),
            (engine(self.folder / "chaos.py", "chaos"), [], "not deterministic"),
            (engine(self.folder / "illegal.py", "illegal"), [], "illegal move"),
            (engine(self.folder / "slow.py", "slow"), ["--max-ms", 500, "--positions", 1], "engine failed"),
            (good, ["--stdlib-only"], "engine failed"),  # imports python-chess
        ]
        for path, extra, expect in cases:
            code, output = tool("guard.py", path, *extra)
            self.assertEqual(code, 1, output)
            self.assertIn(expect, output)

    def test_relative_run_keeps_a_proven_gain(self):
        spec = importlib.util.spec_from_file_location("ratchet", ROOT / "skills/ratchet/scripts/ratchet.py")
        ratchet = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ratchet)
        repo = self.folder / "repo"
        engine(repo / "main.py", "random")
        previous = Path.cwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, previous)
        for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.com"], ["config", "user.name", "T"],
                     ["config", "core.autocrlf", "false"], ["add", "."], ["commit", "-qm", "start"]):
            subprocess.run(["git", *args], check=True, capture_output=True)
        python = f'"{sys.executable}"'

        def run(*args):
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(out), \
                    mock.patch.dict(os.environ, {"RATCHET_HOME": str(self.folder)}):
                code = ratchet.main(list(args))
            return code, out.getvalue()

        code, output = run("init", "chess", "--goal", "stronger", "--direction", "max", "--relative",
                           "--check", f'{python} "{ARENA / "match.py"}" main.py --games 60 --seed 3',
                           "--guard", f'{python} "{ARENA / "guard.py"}" main.py --max-bytes 4096 --positions 3 --max-ms 30000')
        self.assertEqual(code, 0, output)
        self.assertIn("Baseline 0", output)
        engine(repo / "main.py", "greedy")
        code, output = run("try", "capture the biggest piece")
        self.assertIn("kept", output)
        engine(repo / "main.py", "random")
        code, output = run("try", "back to random")
        self.assertIn("undone", output)
        self.assertIn('STYLE = "greedy"', (repo / "main.py").read_text())


if __name__ == "__main__":
    unittest.main()
