#!/usr/bin/env python3
"""Guard a chess engine for a ratchet run: size, legal moves, speed, and the same moves on a rerun.

Plays the engine on fixed positions in two fresh processes. Exits 0 when every
check holds, else prints what broke and exits 1.
"""

import argparse
import os
import random
import sys

import chess

sys.dont_write_bytecode = True  # no __pycache__ in a locked arena folder
from match import Engine, command, opening
from pack import pack


def run(cmd, positions, limit):
    engine = Engine(cmd)
    try:
        return [engine.move(moves, limit) for moves in positions]
    finally:
        engine.close()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="guard.py", description=__doc__.splitlines()[0])
    parser.add_argument("engine", help="the engine file, like main.py")
    parser.add_argument("--max-bytes", type=int, help="largest the engine file may be, like 4096")
    parser.add_argument("--packed", action="store_true", help="hold --max-bytes to the size after pack.py, not the source")
    parser.add_argument("--max-ms", type=int, default=3000, help="slowest a move may be")
    parser.add_argument("--positions", type=int, default=6, help="positions to play")
    parser.add_argument("--stdlib-only", action="store_true", help="run with python -I -S, so a non-stdlib import fails")
    args = parser.parse_args(argv)

    size = len(pack(open(args.engine, encoding="utf-8").read())) if args.packed else os.path.getsize(args.engine)
    if args.max_bytes and size > args.max_bytes:
        sys.exit(f"{args.engine} is {size} bytes{' packed' if args.packed else ''}, over {args.max_bytes}")
    rng = random.Random(1)
    positions = [[]] + [opening(rng, rng.randrange(8, 30)) for _ in range(args.positions - 1)]
    cmd, limit = command(args.engine, args.stdlib_only), args.max_ms / 1000
    try:
        first, second = run(cmd, positions, limit), run(cmd, positions, limit)
    except Exception as error:
        sys.exit(f"engine failed on a guard position: {type(error).__name__} {error} (crash, non-stdlib import, or over {args.max_ms} ms)")
    for moves, (move, seconds), (again, _) in zip(positions, first, second):
        board = chess.Board()
        for ply in moves:
            board.push_uci(ply)
        try:
            legal = chess.Move.from_uci(move) in board.legal_moves
        except ValueError:
            legal = False
        if not legal:
            sys.exit(f"illegal move {move} in {board.fen()}")
        if move != again:
            sys.exit(f"not deterministic: {move} then {again} in {board.fen()}")
    slowest = max(seconds for _, seconds in first + second)
    print(f"guard ok: {size} bytes{' packed' if args.packed else ''}, {len(positions)} positions, slowest move {slowest * 1000:.0f} ms")


if __name__ == "__main__":
    main()
