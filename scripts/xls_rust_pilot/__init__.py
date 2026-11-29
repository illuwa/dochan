"""Recordable Python reference for the XLS worksheet cell decoder pilot."""

import struct


def decode_cell_records(data: bytes) -> bytes:
    """Return normalized cell records until the first record handled by Python."""
    output = bytearray()
    offset = 0
    while offset + 4 <= len(data):
        kind, size = struct.unpack_from("<HH", data, offset)
        start = offset + 4
        end = start + size
        if end > len(data):
            break
        if kind == 0x0208 and size >= 2:
            row, = struct.unpack_from("<H", data, start)
            cells = [(row, 0, 0, 0)]
        elif kind in (0x0201, 0x0001) and size >= 6:
            row, col = struct.unpack_from("<HH", data, start)
            if col >= 256:
                break
            cells = [(row, col, 0, 0)]
        elif kind in (0x00BE, 0x00BD) and size >= (8 if kind == 0x00BE else 12):
            row, first = struct.unpack_from("<HH", data, start)
            last, = struct.unpack_from("<H", data, end - 2)
            stride = 2 if kind == 0x00BE else 6
            if not first <= last < 256 or size - 6 != stride * (last - first + 1):
                break
            if kind == 0x00BE:
                cells = [(row, col, 0, 0) for col in range(first, last + 1)]
            else:
                cells = [
                    (row, col, *struct.unpack_from("<HI", data, start + 4 + 6 * index))
                    for index, col in enumerate(range(first, last + 1))
                ]
        elif (
            (kind in (0x00FD, 0x027E) and size >= 10)
            or (kind in (0x0203, 0x0003) and size >= 14)
        ):
            payload = "<I" if kind in (0x00FD, 0x027E) else "<Q"
            row, col, xf = struct.unpack_from("<HHH", data, start)
            if col >= 256:
                break
            value, = struct.unpack_from(payload, data, start + 6)
            cells = [(row, col, xf, value)]
        else:
            break
        for row, col, xf, value in cells:
            output.extend(struct.pack("<QHHHHQ", end, kind, row, col, xf, value))
        offset = end
    return bytes(output)
