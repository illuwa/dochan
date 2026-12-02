"""Emit deterministic synthetic XLS cell streams for rust-anything record."""

import json
import random
import struct


def _record(kind, body):
    return struct.pack("<HH", kind, len(body)) + body


def _inputs():
    rng = random.Random(9450)
    pack = struct.pack
    yield b""
    yield b"\x01\x02"
    for _ in range(270):
        row = rng.randrange(65536)
        col = rng.randrange(256)
        count = rng.randint(1, min(24, 256 - col))
        last = col + count - 1
        xf = rng.randrange(65536)
        commands = [
            _record(0x0208, pack("<H", row)),
            _record(rng.choice((0x0201, 0x0001)), pack("<HHH", row, col, xf)),
            _record(0x00FD, pack("<HHHI", row, col, xf, rng.randrange(2**32))),
            _record(0x027E, pack("<HHHI", row, col, xf, rng.randrange(2**32))),
            _record(rng.choice((0x0203, 0x0003)), pack("<HHHQ", row, col, xf, rng.randrange(2**64))),
            _record(0x00BE, pack("<HH", row, col) + pack("<H", xf) * count + pack("<H", last)),
            _record(0x00BD, pack("<HH", row, col) + pack("<HI", xf, rng.randrange(2**32)) * count + pack("<H", last)),
        ]
        rng.shuffle(commands)
        content = b"".join(commands)
        yield content
        yield content[:rng.randrange(len(content))] + b"\x03"
    yield _record(0x0201, pack("<HHH", 5, 256, 0))
    yield _record(0x00BE, pack("<HHHH", 0, 1, 0, 3))
    yield _record(0x000A, b"") + _record(0x0208, pack("<H", 3))


if __name__ == "__main__":
    for data in _inputs():
        print(json.dumps({"fn": "decode_cell_records", "args": [{"$bytes": list(data)}]}))
