"""QR encoder: ISO test vectors, structure, and a round trip through an independent reader."""
from __future__ import annotations

import pytest

from app.core import qr


def test_reed_solomon_matches_iso_examples():
    # ISO/IEC 18004 Annex I: "01234567", version 1-M
    data = [0x10, 0x20, 0x0C, 0x56, 0x61, 0x80, 0xEC, 0x11, 0xEC, 0x11, 0xEC, 0x11, 0xEC, 0x11, 0xEC, 0x11]
    assert qr.rs_remainder(data, qr.rs_divisor(10)) == [0xA5, 0x24, 0xD4, 0xC1, 0xED, 0x36, 0xC7, 0x87, 0x2C, 0x55]
    # "HELLO WORLD", version 1-Q
    data = [0x20, 0x5B, 0x0B, 0x78, 0xD1, 0x72, 0xDC, 0x4D, 0x43, 0x40, 0xEC, 0x11, 0xEC]
    assert qr.rs_remainder(data, qr.rs_divisor(13)) == [0xA8, 0x48, 0x16, 0x52, 0xD9, 0x36, 0x9C, 0x00, 0x2E, 0x0F,
                                                        0xB4, 0x7A, 0x10]


def _format_bits(m) -> int:
    """First copy of the 15 format bits, read back from the symbol (bit 0 = LSB as drawn)."""
    coords = [(8, i) for i in range(6)] + [(8, 7), (8, 8), (7, 8)] + [(14 - i, 8) for i in range(9, 15)]
    return sum(1 << i for i, (x, y) in enumerate(coords) if m[y][x])


def test_format_and_version_information():
    m = qr.encode("x")
    bits = _format_bits(m)
    # every valid format word (BCH(15,5) masked with 0x5412) for ECC level M
    valid = {}
    for mask in range(8):
        data = 0 << 3 | mask
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        valid[(data << 10 | rem) ^ 0x5412] = mask
    assert bits in valid
    assert valid  # M + mask 0 is the well-known 101010000010010
    assert 0b101010000010010 in valid and valid[0b101010000010010] == 0
    # version 7 information word from the spec: 000111110010010100
    big = qr.encode("a" * 120)
    assert len(big) >= 45
    v = (len(big) - 17) // 4
    if v == 7:
        word = sum(1 << i for i in range(18) if big[i // 3][len(big) - 11 + i % 3])
        assert word == 0b000111110010010100


def test_structure_finder_timing_dark_module():
    m = qr.encode("http://192.168.1.23:8765/abcdefghijklmnop/")
    n = len(m)
    assert (n - 17) % 4 == 0
    for ox, oy in ((0, 0), (n - 7, 0), (0, n - 7)):
        for d in range(7):
            assert m[oy][ox + d] and m[oy + 6][ox + d] and m[oy + d][ox] and m[oy + d][ox + 6]
        assert m[oy + 3][ox + 3]
    assert [m[6][x] for x in range(8, n - 8)] == [x % 2 == 0 for x in range(8, n - 8)]
    assert m[n - 8][8], "dark module"


# -- independent reader -------------------------------------------------------------------------------------
def _function_mask(ver: int) -> list[list[bool]]:
    mat = qr._Matrix(ver, qr.ECL_M)
    mat.draw_function_patterns()
    return mat.isfunction


def _read(m) -> str:
    n = len(m)
    ver = (n - 17) // 4
    fbits = _format_bits(m) ^ 0x5412
    ecl_bits, mask = (fbits >> 13) & 3, (fbits >> 10) & 7
    ecl = {1: qr.ECL_L, 0: qr.ECL_M, 3: qr.ECL_Q, 2: qr.ECL_H}[ecl_bits]
    conds = [lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
             lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
             lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
             lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0]
    func = _function_mask(ver)
    bits = []
    col = n - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(n - 1, -1, -1) if upward else range(n)
        for y in rows:
            for x in (col, col - 1):
                if not func[y][x]:
                    bits.append(m[y][x] ^ conds[mask](x, y))
        upward = not upward
        col -= 2
    raw = [int("".join("1" if b else "0" for b in bits[i:i + 8]), 2) for i in range(0, len(bits) // 8 * 8, 8)]
    nblocks = qr._NUM_ERROR_CORRECTION_BLOCKS[ecl][ver]
    ecclen = qr._ECC_CODEWORDS_PER_BLOCK[ecl][ver]
    total = qr._num_raw_data_modules(ver) // 8
    short = nblocks - total % nblocks
    lens = [total // nblocks - ecclen + (0 if i < short else 1) for i in range(nblocks)]
    blocks = [[] for _ in range(nblocks)]
    k = 0
    for i in range(max(lens)):
        for b in range(nblocks):
            if i < lens[b]:
                blocks[b].append(raw[k])
                k += 1
    eccs = [[] for _ in range(nblocks)]
    for _ in range(ecclen):
        for b in range(nblocks):
            eccs[b].append(raw[k])
            k += 1
    div = qr.rs_divisor(ecclen)
    for d, e in zip(blocks, eccs):
        assert qr.rs_remainder(d, div) == e, "error correction mismatch"
    data = [c for blk in blocks for c in blk]
    stream = "".join(f"{c:08b}" for c in data)
    assert stream[:4] == "0100"
    nlen = 8 if ver <= 9 else 16
    count = int(stream[4:4 + nlen], 2)
    body = stream[4 + nlen: 4 + nlen + count * 8]
    return bytes(int(body[i:i + 8], 2) for i in range(0, len(body), 8)).decode("utf-8")


@pytest.mark.parametrize("text", ["A", "http://10.0.0.5:8765/AbC-_x/", "http://192.168.100.200:65535/" + "z" * 16 + "/",
                                  "héllo wörld ✓", "x" * 300])
def test_round_trip(text):
    assert _read(qr.encode(text)) == text


def test_qimage_has_quiet_zone():
    img = qr.to_qimage(qr.encode("hi"), scale=4, border=4)
    assert img.width() == img.height() == (21 + 8) * 4
    assert img.pixelColor(2, 2).lightness() == 255 and img.pixelColor(16, 16).lightness() == 0
