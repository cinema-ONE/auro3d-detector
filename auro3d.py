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

  layout     Header bits 40-45, read in bit planes 0, 1 and 2 on a channel
             that carries no payload, take one of five values that map to the
             Auro layout.  Bit 0 alone is not enough: 9.1 and 11.1 are
             identical there.

Everything here was derived by measurement from commercial discs and from
Auro's own published white papers and patent US8620465.  No SDK, no NDA and
no proprietary specification was used, which is why it can be published.

The layout mapping here is EMPIRICAL -- derived from 11 streams labelled by a
hardware decoder, then blind-tested on 10 more: 9 valid trials, 9 correct.  It
predicts well; it is not a parse of the format.

almirus/Orua-D3 <https://github.com/almirus/Orua-D3> DOES parse it: block size
and the multiplex parameter are read from the header, CRC16-CCITT validates
the block, and the layout comes from ADOL opcode 0x1E.  That is the better
route, and MediaInfoLib PR #2531 builds on it.  Prefer it where a dependency
on a C++ library or a larger implementation is acceptable; this module exists
for the case where stdlib + ffmpeg is the whole budget.

Usage:
    python3 auro3d.py FILE [--stream N] [--seconds S] [--skip S] [--json]
"""

from __future__ import annotations

import argparse
import json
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
PHASE_LOCK = 0.90      # share of a channel's hits that must share one phase
MIN_HITS = 8           # fewest sync hits worth believing in a channel
MIN_VOTES = 2          # channels that must agree on a phase

# Header bits 40-45 in bit planes 0, 1, 2, on a channel carrying no payload.
LAYOUTS = {
    ("101011", "001001", "001101"): "Auro 9.1",
    ("101000", "001010", "001101"): "Auro 10.1",
    ("101011", "001010", "001100"): "Auro 11.1",
    ("101011", "001011", "001101"): "Auro 13.1",
    ("101011", "001011", "001100"): "Auro 11.1 (7+4)",
}

FIELD_FROM, FIELD_TO = 40, 46          # header bit range holding the field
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

def _block_size_at(s, start):
    """Block length in samples, read out of the first eight samples."""
    w = [s[start + i] & 0xFFFFFFFF for i in range(8)]
    a = (w[0] & 4) | ((w[1] >> 1) & 3)
    b = ((4 * a) & 0xF8) | (w[2] & 4) | ((w[3] >> 1) & 3)
    c = ((4 * b) & 0x78) | (w[4] & 4) | ((w[5] >> 1) & 2) | (1 if (w[6] & 4) else 0)
    raw = ((4 * w[7]) & 0x10) | (32 * c)
    return 1000 if raw == 0x3D0 else raw + 16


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


def _crc_valid_blocks(s, frames, want=24):
    """Sync candidates in one channel whose CRC checks out. Stops at `want`."""
    good, sizes, tried, run = [], Counter(), 0, 0
    for i in range(frames):
        if s[i] & 1:
            run += 1
            if run == SYNC_LEN:
                p = i - SYNC_LEN + 1
                bs = _block_size_at(s, p)
                if MIN_GRID <= bs <= MAX_GRID and p + bs <= frames:
                    tried += 1
                    if _crc_over(s, p, bs) == _expected_crc_at(s, p):
                        good.append(p)
                        sizes[bs] += 1
                        if len(good) >= want:
                            return good, sizes, tried
        else:
            run = 0
    return good, sizes, tried


# --- presence ---------------------------------------------------------------

def _sync_positions(a, nch, ch, frames):
    """Frame indices where a run of SYNC_LEN consecutive bit-0 ones begins."""
    out, run = [], 0
    for fi in range(frames):
        if _sample(a, nch, fi, ch):
            run += 1
            if run == SYNC_LEN:
                out.append(fi - SYNC_LEN + 1)
        else:
            run = 0
    return out


def _find_grid(per_channel):
    """Discover the block grid as the modal gap between consecutive syncs.

    Never assume a value. Grids of 800, 960, 1000 and 1024 samples have all
    been observed, with 1000 and 1024 each appearing at both 48 and 96 kHz --
    it is a per-stream property that does not follow the sample rate.
    """
    gaps = Counter()
    for pos in per_channel:
        if len(pos) >= MIN_HITS:
            gaps.update(pos[i + 1] - pos[i] for i in range(len(pos) - 1))
    ok = [(g, n) for g, n in gaps.items() if MIN_GRID <= g <= MAX_GRID]
    return max(ok, key=lambda gn: gn[1])[0] if ok else None


# --- layout -----------------------------------------------------------------

def _payload_channels(a, nch, frames, positions, grid):
    """Channels carrying payload, not merely the sync.

    In a carrying channel bit 0 sits near 40-50% ones; in one that carries
    only the sync it sits near 3%. Probe across the block, never at the sync
    sample -- every channel reads 1 there.
    """
    probe = [p + off for p in positions[:120]
             for off in range(SYNC_LEN + 48, grid, 7)]
    probe = [q for q in probe if q < frames]
    if len(probe) < 2000:
        return []
    shares = [sum(_sample(a, nch, q, c) for q in probe) / len(probe)
              for c in range(nch)]
    return [c for c, s in enumerate(shares) if s >= 0.15]


def _read_layout(a, nch, frames, positions, carrying, grid):
    """Read the layout field from a channel that carries no payload.

    Returns (layout, field, channel). On a quad carrier every channel carries
    payload, so no header-only channel exists and the field cannot be read.
    """
    clean = [c for c in range(nch) if c not in carrying]
    if not clean:
        return None, None, None
    # the quietest clean channel is the most reliably header-only
    probe = [p + off for p in positions[:120]
             for off in range(SYNC_LEN + 48, grid, 7) if p + off < frames]
    ch = min(clean, key=lambda c: sum(_sample(a, nch, q, c) for q in probe))
    field = []
    for bit in (0, 1, 2):
        s = ""
        for b in range(FIELD_FROM, FIELD_TO):
            hits = [p for p in positions if p + SYNC_LEN + b < frames]
            if not hits:
                return None, None, ch
            share = sum(_sample(a, nch, p + SYNC_LEN + b, ch, bit)
                        for p in hits) / len(hits)
            s += "1" if share > 0.99 else ("0" if share < 0.01 else ".")
        field.append(s)
    return LAYOUTS.get(tuple(field)), tuple(field), ch


# --- public API -------------------------------------------------------------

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
    # block is a far stronger check than any statistical test on the sync, so
    # the first channel that yields validated blocks settles presence.
    best = None
    for c in range(nch):
        chan = [a[i * nch + c] >> 8 for i in range(frames)]   # 24-bit signed
        good, sizes, tried = _crc_valid_blocks(chan, frames)
        if good and (best is None or len(good) > len(best[1])):
            best = (c, good, sizes, tried, chan)
        if best and len(best[1]) >= 24:
            break

    if best is None:
        return AuroResult(present=False,
                          reason="no block passed CRC validation",
                          channels=nch, sample_rate=rate)

    ch, good, sizes, tried, chan = best
    grid = sizes.most_common(1)[0][0]
    phase = good[0] % grid

    # CRC has settled presence. Walk the grid to collect every block in the
    # window -- checking only the cheap sync -- so the layout field is averaged
    # over hundreds of blocks rather than the two dozen validated above.
    positions = [p for p in range(phase, frames - SYNC_LEN, grid)
                 if all(chan[p + k] & 1 for k in range(SYNC_LEN))]
    if len(positions) < len(good):
        positions = good

    carrying = _payload_channels(a, nch, frames, positions, grid)
    layout, field, field_ch = _read_layout(a, nch, frames, positions, carrying, grid)

    return AuroResult(
        present=True,
        layout=layout,
        layout_confidence="best-effort" if layout else None,
        layout_note=None if layout else (
            "no payload-free channel to read the field from"
            if field_ch is None else "field value not in the known table"),
        carrier=CARRIERS.get(nch, f"{nch}ch"),
        channels=nch,
        sample_rate=rate,
        grid=grid,
        blocks_per_second=round(rate / grid, 1),
        phase=phase,
        crc_valid_blocks=f"{len(good)}/{tried}",
        crc_channel=ch,
        payload_channels=carrying,
        field=field,
        field_channel=field_ch,
        blocks=len(positions),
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
        line += f"  layout {r['layout']}" if r["layout"] else "  layout unreadable"
        print(line)
        print(f"  grid {r['grid']} samples ({r['blocks_per_second']}/s), "
              f"phase {r['phase']}, CRC-valid {r['crc_valid_blocks']} "
              f"on ch{r['crc_channel']}, {r['blocks']} blocks read")
    return 0 if r["present"] else 1


if __name__ == "__main__":
    sys.exit(main())
