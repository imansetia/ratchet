"""A toy UCI engine for the arena tests. Tests copy it and change STYLE."""

import random
import sys
import time

import chess

STYLE = "greedy"
VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9}



def mates(board, move):
    board.push(move)
    try:
        return board.is_checkmate()
    finally:
        board.pop()


board = chess.Board()
for line in sys.stdin:
    words = line.split()
    if not words:
        continue
    if words[0] == "position":
        board = chess.Board()
        for move in words[3:]:
            board.push_uci(move)
    elif words[0] == "go":
        moves = sorted(board.legal_moves, key=chess.Move.uci)
        if STYLE == "greedy":
            # mate first, then the biggest capture; ties break by position so it does not shuffle into repetition draws
            rank = {m: (100 if board.gives_check(m) and mates(board, m) else 0)
                    + VALUE.get(board.piece_type_at(m.to_square), 0) for m in moves}
            top = max(rank.values())
            move = random.Random(board.fen()).choice([m for m in moves if rank[m] == top]).uci()
        elif STYLE == "random":
            move = random.Random(board.fen()).choice(moves).uci()
        elif STYLE == "chaos":
            move = random.choice(moves).uci()
        elif STYLE == "nodes":  # shows whether the arena sent 'go nodes N'
            move = (moves[0] if "nodes" in words else moves[-1]).uci()
        elif STYLE == "slow":
            time.sleep(1.5)
            move = moves[0].uci()
        else:
            move = "a1a1"
        print(f"bestmove {move}", flush=True)
    elif words[0] == "quit":
        break
