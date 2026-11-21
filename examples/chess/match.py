#!/usr/bin/env python3
"""Play a UCI chess engine against the best version of itself and print its Elo gain.

Made for a --relative ratchet run: the new engine is <engine> in this checkout, the
old one is the same path under $RATCHET_BEST (or --old). Games come in pairs on
one opening, each side white once. An SPRT stops the match once the result is clear.
The last line is the score: the Elo gain when the SPRT accepts it, 0 when the result
is within --elo1 of equal, else the (negative) gain. A step that is not proven better
never counts as a win, and try --fix can keep a repair that is not clearly worse.

Needs python-chess for the referee only; the engines can be anything that speaks
"position startpos moves ..." / "go" / "bestmove ...".
"""

import argparse
import math
import os
import queue
import random
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import chess

MATERIAL = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9}


class Engine:
    def __init__(self, command):
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.lines = queue.Queue()
        threading.Thread(target=self.pump, daemon=True).start()

    def pump(self):
        # A reader thread, so a move can time out without blocking on readline.
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def move(self, moves, limit, nodes=None):
        """The engine's move in UCI and the seconds it took. Raises on a crash or a timeout."""
        go = f"go nodes {nodes}" if nodes else "go"
        self.process.stdin.write(f"position startpos{' moves ' + ' '.join(moves) if moves else ''}\n{go}\n")
        self.process.stdin.flush()
        start = time.monotonic()
        while True:
            line = self.lines.get(timeout=max(0.0, limit - (time.monotonic() - start)))
            if line is None:
                raise EOFError("engine exited")
            if line.startswith("bestmove"):
                return line.split()[1], time.monotonic() - start

    def close(self):
        try:
            self.process.stdin.write("quit\n")
            self.process.stdin.close()
            self.process.wait(1)
        except (OSError, subprocess.TimeoutExpired):
            self.process.kill()


def command(path, stdlib_only=False):
    return [sys.executable, *(["-I", "-S"] if stdlib_only else []), path]


def opening(rng, plies):
    # shortcut: random legal plies, not a book; pairs cancel the bias of a lopsided opening. Use a real book to rank engines.
    while True:
        board = chess.Board()
        for _ in range(plies):
            moves = list(board.legal_moves)
            if not moves:
                break
            board.push(rng.choice(moves))
        else:
            if not board.is_game_over():
                return [move.uci() for move in board.move_stack]


def play(new, old, moves, new_white, limit, max_plies, nodes=None):
    """One game from the opening moves. Returns new's points (1, 0.5, 0) and a reason."""
    board = chess.Board()
    for move in moves:
        board.push_uci(move)
    engines = {True: Engine(new if new_white else old), False: Engine(old if new_white else new)}
    try:
        while True:
            outcome = board.outcome(claim_draw=True)
            if outcome:
                white, reason = {True: 1, False: 0, None: 0.5}[outcome.winner], outcome.termination.name.lower()
                break
            if board.ply() >= max_plies:
                lead = sum(value * (len(board.pieces(piece, True)) - len(board.pieces(piece, False)))
                           for piece, value in MATERIAL.items())
                white, reason = (1 if lead >= 5 else 0 if lead <= -5 else 0.5), "adjudicated"
                break
            side = board.turn
            try:
                uci, _ = engines[side].move([m.uci() for m in board.move_stack], limit, nodes)
                move = chess.Move.from_uci(uci)
                if move not in board.legal_moves:
                    raise ValueError(uci)
            except queue.Empty:
                white, reason = (0 if side else 1), "forfeit: time"
                break
            except (ValueError, IndexError, EOFError, OSError) as error:
                white, reason = (0 if side else 1), f"forfeit: {type(error).__name__} {error}"
                break
            board.push(move)
    finally:
        for engine in engines.values():
            engine.close()
    return (white if new_white else 1 - white), reason


def expected(elo):
    return 1 / (1 + 10 ** (-elo / 400))


def elo(wins, draws, losses):
    games = wins + draws + losses
    score = min(max((wins + draws / 2) / games, 1e-3), 1 - 1e-3)
    return -400 * math.log10(1 / score - 1)


def llr(wins, draws, losses, elo0, elo1):
    """Log-likelihood ratio of elo1 over elo0, the normal approximation of the trinomial GSPRT."""
    games = wins + draws + losses
    if not games:
        return 0.0
    score = (wins + draws / 2) / games
    # one virtual draw keeps the variance above 0, so a clean sweep can still be accepted
    variance = (wins * (1 - score) ** 2 + (draws + 1) * (0.5 - score) ** 2 + losses * score ** 2) / (games + 1)
    if not variance:
        return 0.0
    s0, s1 = expected(elo0), expected(elo1)
    return (s1 - s0) * (2 * score - s0 - s1) * games / (2 * variance)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="match.py", description=__doc__.splitlines()[0])
    parser.add_argument("engine", help="the engine file, like main.py")
    parser.add_argument("--old", help="the old engine file (default: the same path under $RATCHET_BEST)")
    parser.add_argument("--games", type=int, default=400, help="most games to play, rounded up to pairs")
    parser.add_argument("--elo0", type=float, default=0, help="SPRT: no better than this")
    parser.add_argument("--elo1", type=float, default=20, help="SPRT: at least this much better")
    parser.add_argument("--alpha", type=float, default=0.05)
    parser.add_argument("--beta", type=float, default=0.05)
    parser.add_argument("--plies", type=int, default=8, help="random opening plies")
    parser.add_argument("--max-plies", type=int, default=200, help="adjudicate on material after this many plies")
    parser.add_argument("--move-ms", type=int, default=10000, help="a move slower than this loses the game")
    parser.add_argument("--nodes", type=int,
                        help="send 'go nodes N' so both engines search less and games run faster; check the full budget at milestones")
    parser.add_argument("--concurrency",type=int, default=os.cpu_count() or 1)
    parser.add_argument("--seed", type=int, help="openings seed (default: random, printed)")
    parser.add_argument("--stdlib-only", action="store_true", help="run engines with python -I -S, so only the standard library loads")
    args = parser.parse_args(argv)

    best = os.environ.get("RATCHET_BEST")
    old_path = args.old or (best and os.path.join(best, args.engine))
    if not old_path or not os.path.isfile(old_path):
        raise SystemExit("No old engine: pass --old, or run under ratchet.py init --relative, which sets $RATCHET_BEST.")
    seed = random.randrange(2 ** 32) if args.seed is None else args.seed
    rng = random.Random(seed)
    new, old = command(args.engine, args.stdlib_only), command(old_path, args.stdlib_only)
    lower, upper = math.log(args.beta / (1 - args.alpha)), math.log((1 - args.beta) / args.alpha)
    counts, forfeits, verdict = {1: 0, 0.5: 0, 0: 0}, 0, "inconclusive"
    pool = ThreadPoolExecutor(args.concurrency)
    jobs = []
    for _ in range((args.games + 1) // 2):
        moves = opening(rng, args.plies)
        jobs += [pool.submit(play, new, old, moves, white, args.move_ms / 1000, args.max_plies, args.nodes)
                 for white in (True, False)]
    try:
        for job in as_completed(jobs):
            points, reason = job.result()
            counts[points] += 1
            forfeits += reason.startswith("forfeit") and points == 0
            ratio = llr(counts[1], counts[0.5], counts[0], args.elo0, args.elo1)
            if ratio >= upper or ratio <= lower:
                verdict = "H1 accepted: better" if ratio >= upper else "H0 accepted: not better"
                break
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    games = sum(counts.values())
    gain = elo(counts[1], counts[0.5], counts[0])
    print(f"seed {seed}  games {games}  W {counts[1]} D {counts[0.5]} L {counts[0]}  new forfeits {forfeits}")
    print(f"elo {gain:+.1f}  LLR {ratio:.2f} ({lower:.2f}, {upper:.2f})  [{args.elo0:g}, {args.elo1:g}]  {verdict}")
    print(f"{score(gain, verdict, args.elo1):.1f}")


def score(gain, verdict, elo1):
    """A proven gain counts; anything within elo1 of equal scores 0, so try --fix keeps a repair; a clear loss shows."""
    if verdict.startswith("H1"):
        return gain
    return 0.0 if gain > -elo1 else gain


if __name__ == "__main__":
    main()
