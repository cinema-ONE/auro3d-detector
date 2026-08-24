#!/usr/bin/env python3
"""Detect Auro-3D in a lossless audio track, and read its channel layout.

Auro-3D carries its height layer in the least-significant bits of an ordinary
PCM carrier -- normally wrapped in DTS-HD MA, sometimes Blu-ray LPCM.  That is
deliberate: a legacy decoder plays the carrier as plain 5.1 or 7.1 and never
knows the height layer is there.  The cost is that no container metadata
mentions Auro-3D at all.  ffprobe reports "DTS-HD MA"; MediaInfo reports
"DTS XLL".  Dolby Atmos and DTS:X both announce themselves; Auro-3D does not.

It can still be found, because the hidden layer has structure:

  presence   Each block opens with sixteen consecutive 1-bits in bit 0,
             written at the same sample offset in EVERY carrier channel, on a
             regular sample grid at a constant phase.  Any one channel can
             produce a long run of 1s by chance -- a band-limited LFE does it
             often -- so the test requires several channels to agree on one
             phase.

  layout     An operand of ADOL opcode 0x1E (ChannelInputConfig), inside a
             small bytecode in the block payload -- at no fixed bit offset,
             and emitted periodically rather than in every block.  Reaching it
             means reading the multiplex parameter m from the header, walking
             the block's fixed preamble, then decoding instructions until 0x1E
             appears.

Everything here was derived by measurement from commercial discs and from
Auro's own published white papers and patent US8620465.  No SDK, no NDA and
no proprietary specification was used, which is why it can be published.

The block header parse, CRC and ADOL walk are almirus/Orua-D3's
reverse-engineering <https://github.com/almirus/Orua-D3>, which came first and
remains the reference; MediaInfoLib PR #2531 builds on it.  Ported here under
the attribution licence its readme grants; errors in the port are mine.

Layout names come in two tiers.  Tier 1 (LAYOUTS) was established
independently against an Auro-3D-certified hardware decoder on this project's
own corpus; those six ids report with no caveat.  Tier 2 falls back to
Orua-D3's decoder tables (MIT since 2026-08-22) for ids this project has not
hardware-verified; those report with an explicit provenance marker.  Ids in
neither tier still report unknown rather than guessing.

Usage:
    python3 auro3d.py FILE [--stream N] [--seconds S] [--skip S] [--json]
"""

from __future__ import annotations

import argparse
import json
import re
import struct
import subprocess
import sys
from array import array
from collections import Counter

__version__ = "0.1.0"
__all__ = ["analyse", "AuroResult"]

# --- constants established by measurement -----------------------------------

SYNC_LEN = 16          # all-ones run in bit 0 that opens every block
MIN_GRID = 64          # plausible block-grid bounds, in samples
MAX_GRID = 65536

# ChannelInputConfig ids (ADOL opcode 0x1E) mapped to layout names. Every
# entry below was established against a hardware decoder on this project's own
# corpus, not copied from another implementation.
LAYOUTS = {
    20: "Auro 8.0",
    30: "Auro 9.1",
    40: "Auro 10.1",
    50: "Auro 11.1",
    54: "Auro 11.1 (7+4)",
    62: "Auro 13.1",
}

# --- tier 2: Orua-D3's decoder tables (MIT) ---------------------------------
#
# Ported from almirus/Orua-D3 `auro_codec_common.py` (MIT, added 2026-08-22),
# itself lifted from the decoder's own `ChannelInputConfig_get_original_layout`
# and `auro_channel_Layout_t_to_string`.  Used only for ids ABSENT from
# LAYOUTS above, and every such answer carries a provenance marker: this
# project has not confirmed these against hardware.  The two tables agree
# with all six hardware-confirmed ids, which is the cross-check that makes
# the fallback responsible rather than hopeful.

_ORUA_CONFIG_LAYOUT = {
    1: 55, 2: 63, 3: 55, 8: 71, 9: 51, 10: 1587, 11: 1587, 12: 51, 15: 1599,
    20: 26163, 30: 26175, 40: 30271, 50: 32319, 53: 32319, 54: 26559,
    60: 65151, 61: 98111, 62: 32703, 64: 3, 66: 7, 67: 119, 68: 127,
    69: 439, 70: 447, 71: 26167, 72: 30263, 73: 32311, 74: 26551, 75: 1983,
    76: 30647, 77: 30655, 78: 32695, 128: 4, 129: 2052, 130: 6148,
}

_ORUA_LAYOUT_NAMES = {
    3: "2.0", 4: "1.0", 7: "3.0", 8: "0.1", 11: "2.1", 12: "1.1", 15: "3.1",
    51: "4.0", 55: "5.0", 59: "4.1", 63: "5.1", 71: "LCRS", 119: "6.0",
    127: "6.1", 435: "7.0_no_C", 439: "7.0", 443: "7.1_no_C", 447: "7.1",
    1539: "2.0_2H", 1543: "3.0_2H", 1547: "2.1_2H", 1551: "3.1_2H",
    1587: "4.0_2H", 1591: "5.0_2H", 1595: "4.1_2H", 1599: "5.1_2H",
    1971: "7.0_2H_no_C", 1975: "7.0_2H", 1979: "7.1_2H_no_C", 1983: "7.1_2H",
    3591: "3.0_3H", 3599: "3.1_3H",
    26163: "4.0_4H", 26167: "5.0_4H", 26171: "4.1_4H", 26175: "5.1_4H",
    26547: "7.0_4H_no_C", 26551: "7.0_4H", 26555: "7.1_4H_no_C",
    26559: "7.1_4H",
    28211: "4.0_5H", 28215: "5.0_5H", 28219: "4.1_5H", 28223: "5.1_5H",
    28595: "7.0_5H_no_C", 28599: "7.0_5H", 28603: "7.1_5H_no_C",
    28607: "7.1_5H",
    30259: "4.0_4H_1T", 30263: "5.0_4H_1T", 30267: "4.1_4H_1T",
    30271: "5.1_4H_1T", 30643: "7.0_4H_1T_no_C", 30647: "7.0_4H_1T",
    30651: "7.1_4H_1T_no_C", 30655: "7.1_4H_1T",
    32307: "4.0_5H_1T", 32311: "5.0_5H_1T", 32315: "4.1_5H_1T",
    32319: "5.1_5H_1T", 32691: "7.0_5H_1T_no_C", 32695: "7.0_5H_1T",
    32699: "7.1_5H_1T_no_C", 32703: "7.1_5H_1T",
    805332543: "5.1_4H_2T", 805332927: "7.1_4H_2T", 805334591: "5.1_5H_2T",
    805334975: "7.1_5H_2T", 1006659519: "9.1_4H_2T", 1006661567: "9.1_5H_2T",
    0xFFFFFF: "NHK_22.2", 15728631: "NHK_22.0", 56649216: "Cube",
    2052: "TestMix2.0", 6148: "TestMix3.0",
}

_COMPLEMENT_RE = re.compile(r"^(\d+)\.(\d)_(\d+)H(?:_(\d+)T)?$")


def _friendly_from_complement(name: str):
    """"5.1_5H_1T" -> "Auro 11.1" -- Auro's own count: mains + heights + top,
    with the LFE after the dot.  Verified against all six hardware-confirmed
    pairs (e.g. 4.0_4H -> Auro 8.0, 7.1_4H -> Auro 11.1).  None when the
    complement is not an Auro-branded shape: no height layer, a _no_C
    variant (its mains count includes the centre it does not have), or a
    special (NHK_22.2, Cube, LCRS, TestMix)."""
    m = _COMPLEMENT_RE.match(name)
    if not m:
        return None
    mains, lfe, heights, top = (int(m.group(1)), m.group(2),
                                int(m.group(3)), int(m.group(4) or 0))
    return f"Auro {mains + heights + top}.{lfe}"


OPCODE_CHANNEL_INPUT_CONFIG = 0x1E
OPS_U16 = {1, 3, 0x5A, 0x5B, 0x5C, 0x5D, 0x5E, 0x5F, 0x60, 0x61, 0x62}
OPS_U8 = {2, 4, 0x1E, 0x1F, 0x41, 0x47, 0x50, 0x51, 0x52, 0x53, 0x54, 0x55,
          0x56, 0x57, 0x58}
OPS_U32 = {0x0E, 0x46, 0x6E, 0x6F, 0x70, 0x71, 0x72, 0x73, 0x74, 0x75, 0x76,
           0x80, 0x81, 0x82, 0x83, 0x84, 0x85, 0x8C, 0x8D, 0x8E, 0x8F, 0x90}
OPS_U24 = {0x64, 0x65, 0x66, 0x67, 0x68, 0x69, 0x6A, 0x6B, 0x6C}
CARRIERS = {2: "2.0", 4: "Quad", 6: "5.1", 8: "7.1"}


class AuroResult(dict):
    """Analysis result. Also a plain dict, so it serialises."""

    def __repr__(self) -> str:
        if not self.get("present"):
            return f"<no Auro-3D: {self.get('reason')}>"
        return (f"<Auro-3D {self.get('layout') or '(layout unreadable)'} "
                f"carrier={self['carrier']} {self['sample_rate']}Hz>")


# --- decoding ---------------------------------------------------------------

def _decode(path: str, stream, seconds: float, skip: float):
    """Decode one audio stream to interleaved 24-bit-in-32 PCM.

    Channel count and sample rate come from the decoder's own WAV header
    rather than from ffprobe: on a Blu-ray .m2ts, ffprobe frequently reports
    channels=0 because it cannot resolve the layout from the container alone.
    """
    wav = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", str(skip), "-i", path,
         "-map", f"0:{stream}", "-t", str(seconds),
         "-c:a", "pcm_s32le", "-f", "wav", "-"],
        capture_output=True).stdout
    if len(wav) < 44 or wav[:4] != b"RIFF":
        return None, 0, 0
    nch = rate = 0
    off = 12
    while off + 8 <= len(wav):
        cid = wav[off:off + 4]
        size = struct.unpack("<I", wav[off + 4:off + 8])[0]
        body = off + 8
        if cid == b"fmt ":
            nch, rate = struct.unpack("<HI", wav[body + 2:body + 8])
        elif cid == b"data":
            end = len(wav) if size in (0, 0xFFFFFFFF) else min(body + size, len(wav))
            raw = wav[body:end]
            a = array("i")
            a.frombytes(raw[:len(raw) - len(raw) % 4])
            return a, nch, rate
        off = body + size + (size & 1)
    return None, nch, rate


def _sample(a, nch, frame, ch, bit=0):
    return (a[frame * nch + ch] >> 8 >> bit) & 1


# --- block header and CRC ----------------------------------------------------
# Method below (block size from the header, and CRC16-CCITT over the three
# bytes of each 24-bit sample with the first byte of the first sixteen masked
# & 0xFD) is almirus/Orua-D3, https://github.com/almirus/Orua-D3, published
# under an MIT-style attribution licence. Ported here; errors are mine.

def _sync_at(s, start, avail):
    """(block_size, m) for a block starting at `start`, or None.

    Both are read out of the block's own first samples.
    """
    if avail < 16:
        return None
    for i in range(16):
        if not (s[start + i] & 1):
            return None
    w = [s[start + i] & 0xFFFFFFFF for i in range(8)]
    a = (w[0] & 4) | ((w[1] >> 1) & 3)
    b = ((4 * a) & 0xF8) | (w[2] & 4) | ((w[3] >> 1) & 3)
    c = ((4 * b) & 0x78) | (w[4] & 4) | ((w[5] >> 1) & 2) | (1 if (w[6] & 4) else 0)
    raw = ((4 * w[7]) & 0x10) | (32 * c)
    block_size = 1000 if raw == 0x3D0 else raw + 16
    it = _MuxTrue(s, start, 3, 44)
    v = 0
    for _ in range(4):
        v = (v << 1) | it.bit()
    if (v + 13) >= 0x19:
        return None
    m = 14 - v
    if m < 3 or avail < block_size:
        return None
    return block_size, m


class _MuxTrue:
    """Bit reader over the block's multiplexed LSBs (pre-header variant)."""

    __slots__ = ("s", "base", "m", "pos")

    def __init__(self, s, base, m, pos):
        self.s, self.base, self.m, self.pos = s, base, m, pos

    def bit(self):
        v, m = self.pos, self.m
        if v > 0x2F:
            if v >= 16 * m:
                idx, rem = v // m, v % m
            else:
                idx = (v - 48) // (m - 3)
                rem = (v - 48) - idx * (m - 3)
            mask = 1 << (m - 1 - rem)
        elif v >= 0x10:
            idx, mask = (v - 16, 2) if v <= 0x1F else (v - 32, 4)
        else:
            idx, mask = v, 1
        self.pos += 1
        return 1 if (self.s[self.base + idx] & mask) else 0


class _MuxPayload:
    """Bit reader over the block payload, where the stride skips the sync."""

    __slots__ = ("s", "base", "m", "pos", "param", "left")

    def __init__(self, s, base, m, pos, param, left):
        self.s, self.base, self.m = s, base, m
        self.pos, self.param, self.left = pos, param, left

    def bit(self):
        v, m, p = self.pos, self.m, self.param
        if v > 0x2F:
            if v >= 16 * m:
                t = (v - m) // p + v
                idx, rem = t // m, t % m
            else:
                idx, rem = (v - 48) // (m - 3), (v - 48) % (m - 3)
            mask = 1 << (m - 1 - rem)
        elif v >= 0x10:
            idx, mask = (v - 16, 2) if v <= 0x1F else (v - 32, 4)
        else:
            idx, mask = v, 1
        self.pos += 1
        return 1 if (self.s[self.base + idx] & mask) else 0

    def read(self, nbits):
        """Read nbits MSB-first, or None if the block is exhausted."""
        if self.left < nbits:
            return None
        self.left -= nbits
        out = 0
        for _ in range(nbits):
            out = (out << 1) | self.bit()
        return out


def _adol_config_id(s, start, block_size, m):
    """Walk the block's ADOL instructions and return the ChannelInputConfig id.

    The layout is not a header field -- it is an operand of opcode 0x1E inside
    a small bytecode, at no fixed bit offset, and only emitted periodically.
    Fixed-position analysis cannot find it; this walks to it.
    """
    left = (block_size * m - ((block_size - 1) // 16)) - 32
    if left <= 0:
        return None
    it = _MuxPayload(s, start, m, 32, 16 * m - 1, left)

    # fixed preamble ahead of the instruction blocks
    for nbits in (8, 1, 1, 1, 1, 4, 8, 8, 1, 1, 2, 4, 8):
        if it.read(nbits) is None:
            return None
    adol_blocks = it.read(8)
    if adol_blocks is None or it.read(8) is None:
        return None
    present = 0
    for _ in range(4):
        v = it.read(8)
        if v is None:
            return None
        if v != 255:
            present += 1
    for _ in range(4):
        if it.read(8) is None:
            return None
    vec = {0: 0, 1: 0, 2: 2, 3: 5}.get(present)
    if vec is None:
        return None
    for _ in range(vec):
        if it.read(32) is None:
            return None

    for _ in range(adol_blocks):
        if it.read(8) != 1:
            return None
        while True:
            op = it.read(8)
            if op is None:
                return None
            if op == 0:
                break
            if op in OPS_U16:
                v = it.read(16)
            elif op in OPS_U8:
                v = it.read(8)
            elif op in OPS_U32:
                v = it.read(32)
            elif op in OPS_U24:
                v = it.read(24)
            elif op == 0x40:
                v = it.read(8)
                if v is not None and it.read(8) is None:
                    return None
            else:
                return None
            if v is None:
                return None
            if op == OPCODE_CHANNEL_INPUT_CONFIG:
                return v
    return None


def _crc_update(crc, b):
    crc = (crc ^ ((b & 0xFF) << 8)) & 0xFFFF
    for _ in range(8):
        crc = ((crc << 1) ^ 0x1021) & 0xFFFF if (crc & 0x8000) else (crc << 1) & 0xFFFF
    return crc


def _crc_over(s, start, length):
    """CRC16-CCITT over all three bytes of every sample in the block."""
    crc = 0
    first = min(length, 16)
    for i in range(first):
        w = s[start + i] & 0xFFFFFFFF
        crc = _crc_update(crc, (w & 0xFF) & 0xFD)     # one bit normalised out
        crc = _crc_update(crc, (w >> 8) & 0xFF)
        crc = _crc_update(crc, (w >> 16) & 0xFF)
    for i in range(first, length):
        w = s[start + i] & 0xFFFFFFFF
        crc = _crc_update(crc, w & 0xFF)
        crc = _crc_update(crc, (w >> 8) & 0xFF)
        crc = _crc_update(crc, (w >> 16) & 0xFF)
    return (~crc) & 0xFFFF


def _expected_crc_at(s, start):
    """The CRC the block claims, gathered from bits of the first 16 samples."""
    v = []
    for x in s[start:start + 16]:
        w = x & 0xFFFFFFFF
        v.append(w & 0xFFFF)
        v.append((w >> 16) & 0xFFFF)
    b4 = lambda i: (2 * (v[i] & 0xFF)) & 4
    v22 = (((2 * v[0]) & 0xFFFFFFFC) | (v[2] & 3)) >> 1
    a = ((((2 * v[4]) & 4) | (8 * (v22 & 3)) | ((v[6] & 0xFF) & 3)) >> 1) & 0xF
    b = (((2 * v[8]) & 4) | (8 * a) | (v[10] & 3)) >> 1
    c = (b4(12) | (8 * b) | (v[14] & 3)) >> 1
    d = (b4(16) | (8 * c) | (v[18] & 3)) >> 1
    e = (b4(20) | (8 * d) | (v[22] & 3)) >> 1
    f = b4(24) | (8 * e) | (v[26] & 3)
    return (((2 * f) & 0xFFFFFFFC) | (v[28] & 2) | ((v[30] >> 1) & 1)) & 0xFFFF


def _crc_valid_blocks(s, frames, want=8):
    """Blocks whose CRC checks out. Returns [(pos, block_size, m)]."""
    good, run = [], 0
    for i in range(frames):
        if s[i] & 1:
            run += 1
            if run == SYNC_LEN:
                p = i - SYNC_LEN + 1
                hdr = _sync_at(s, p, frames - p)
                if hdr:
                    bs, m = hdr
                    if MIN_GRID <= bs <= MAX_GRID and p + bs <= frames:
                        if _crc_over(s, p, bs) == _expected_crc_at(s, p):
                            good.append((p, bs, m))
                            if len(good) >= want:
                                return good
        else:
            run = 0
    return good


def analyse(path: str, stream="a:0", seconds: float = 12.0,
            skip: float = 20.0) -> AuroResult:
    """Analyse one audio stream. Returns an AuroResult.

    `seconds` of audio are decoded starting `skip` seconds in. Seeking a
    little way past the start matters: leading silence carries no blocks.
    """
    a, nch, rate = _decode(path, stream, seconds, skip)
    if a is None or nch <= 0 or not len(a):
        return AuroResult(present=False, reason="no audio decoded")
    frames = len(a) // nch
    if frames < 20000:
        return AuroResult(present=False, reason="too little audio decoded",
                          channels=nch, sample_rate=rate)

    # CRC-validate blocks channel by channel. A 16-bit CRC over the whole
    # block is far stronger than any statistical test on the sync alone, so
    # the first channel yielding validated blocks settles presence.
    best = None
    for c in range(nch):
        chan = [a[i * nch + c] >> 8 for i in range(frames)]   # 24-bit signed
        good = _crc_valid_blocks(chan, frames)
        if good:
            best = (c, good, chan)
            break

    if best is None:
        return AuroResult(present=False,
                          reason="no block passed CRC validation",
                          channels=nch, sample_rate=rate)

    ch, good, chan = best
    grid = Counter(bs for _, bs, _ in good).most_common(1)[0][0]

    # Layout comes from the ADOL bytecode. It is emitted periodically rather
    # than in every block, so try each validated block until one carries it.
    config_id = None
    for p, bs, m in good:
        config_id = _adol_config_id(chan, p, bs, m)
        if config_id is not None:
            break
    layout = LAYOUTS.get(config_id)
    layout_source = "hardware-verified" if layout else None
    # The speaker complement is Orua-D3 knowledge either way; report it
    # whenever their tables know the id, hardware-confirmed or not.
    mask = _ORUA_CONFIG_LAYOUT.get(config_id) if config_id is not None else None
    complement = _ORUA_LAYOUT_NAMES.get(mask) if mask is not None else None
    if layout is None and complement is not None:
        # Tier 2: known to Orua-D3's decoder tables, not verified here.
        layout = _friendly_from_complement(complement) or complement
        layout_source = "orua-d3-table"
    if layout is None:
        note = ("no ADOL ChannelInputConfig found in any validated block"
                if config_id is None else
                f"ChannelInputConfig id {config_id} not in either table")
    elif layout_source == "orua-d3-table":
        note = (f"id {config_id} named via Orua-D3's decoder tables (MIT); "
                "not confirmed against hardware by this project")
    else:
        note = None

    return AuroResult(
        present=True,
        layout=layout,
        layout_source=layout_source,
        layout_complement=complement,
        layout_note=note,
        config_id=config_id,
        carrier=CARRIERS.get(nch, f"{nch}ch"),
        channels=nch,
        sample_rate=rate,
        grid=grid,
        blocks_per_second=round(rate / grid, 1),
        crc_valid_blocks=len(good),
        crc_channel=ch,
        multiplex_m=good[0][2],
    )


# --- CLI --------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Detect Auro-3D in a lossless audio track and read its layout.")
    ap.add_argument("file")
    ap.add_argument("--stream", default="a:0",
                    help="ffmpeg stream specifier (default: a:0)")
    ap.add_argument("--seconds", type=float, default=12.0)
    ap.add_argument("--skip", type=float, default=20.0,
                    help="seek this far in first; leading silence has no blocks")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--version", action="version", version=__version__)
    args = ap.parse_args(argv)

    r = analyse(args.file, args.stream, args.seconds, args.skip)
    if args.json:
        print(json.dumps(r, indent=2))
    elif not r["present"]:
        print(f"no Auro-3D  ({r['reason']})")
    else:
        line = f"Auro-3D  carrier {r['carrier']}  {r['sample_rate']} Hz"
        if not r["layout"]:
            line += "  layout unknown"
        elif r["layout_source"] == "orua-d3-table":
            line += f"  layout {r['layout']} [per Orua-D3, unverified]"
        else:
            line += f"  layout {r['layout']}"
        print(line)
        print(f"  block {r['grid']} samples ({r['blocks_per_second']}/s), m={r['multiplex_m']}, "
              f"{r['crc_valid_blocks']} CRC-valid blocks on ch{r['crc_channel']}, "
              f"ChannelInputConfig {r['config_id']}")
    return 0 if r["present"] else 1


if __name__ == "__main__":
    sys.exit(main())
