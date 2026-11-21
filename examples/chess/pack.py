#!/usr/bin/env python3
"""Pack a Python file into a self-unpacking lzma one-liner, the way 4 KB engines ship.

    python pack.py engine.py main.py    # writes the packed file and prints its size

The output is latin-1 source: '#coding:l1' and exec(lzma.decompress('<payload>'.encode('l1'))).
Only the bytes Python can't hold in a string literal are escaped.
"""

import lzma
import sys

ESCAPE = {0x5C: b"\\\\", 0x27: b"\\'", 0x0A: b"\\n", 0x0D: b"\\r"}


def pack(source):
    data = lzma.compress(source.encode(), format=lzma.FORMAT_ALONE, preset=9 | lzma.PRESET_EXTREME)
    out = bytearray()
    for index, byte in enumerate(data):
        if byte == 0:
            following = data[index + 1:index + 2]
            out += b"\\x00" if following and 0x30 <= following[0] <= 0x37 else b"\\0"  # a digit after \0 would read as octal
        else:
            out += ESCAPE.get(byte, bytes([byte]))
    return b"#coding:l1\nimport lzma;exec(lzma.decompress('" + bytes(out) + b"'.encode('l1')))\n"


if __name__ == "__main__":
    packed = pack(open(sys.argv[1], encoding="utf-8").read())
    with open(sys.argv[2], "wb") as handle:
        handle.write(packed)
    print(len(packed))
