# auro3d-detector

> ### Read this first
>
> **[almirus/Orua-D3](https://github.com/almirus/Orua-D3) is the more complete
> work, and [MediaInfoLib PR #2531](https://github.com/MediaArea/MediaInfoLib/pull/2531)
> builds on it.** It genuinely *parses* the format — block size and the
> multiplex parameter read from the header, CRC16-CCITT validation, and the
> ADOL bytecode walked to opcode `0x1E` (`ChannelInputConfig`) for the layout.
> If you want Auro-3D detection, start there.
>
> This repository is a smaller, independently-derived detector that reaches the
> same answers by a different and weaker route. It is kept for two reasons: it
> is dependency-light (stdlib + ffmpeg, ~300 lines), and it carries a
> **validation corpus labelled by certified hardware** rather than by another
> software implementation. Orua-D3 reproduces that corpus exactly — 7 of 7,
> both negatives included.

Detect **Auro-3D** in a lossless audio track, and read its channel layout —
from the file alone, with no licence, no SDK and no NDA.

```console
$ auro3d.py "Daylight (1996).mkv" --stream 5
Auro-3D  carrier 5.1  48000 Hz  layout Auro 11.1
  grid 1000 samples (48.0/s), phase 832, 6/6 channels agree, 576/576 syncs
```

## Why this exists

Dolby Atmos and DTS:X announce themselves in the bitstream, and every tool
reports them. **Auro-3D does not.** Its height layer hides in the
least-significant bits of an ordinary PCM carrier — usually wrapped in
DTS-HD MA, sometimes Blu-ray LPCM — so that a legacy decoder plays the
carrier as plain 5.1 or 7.1 and never knows the height layer is there.

That backwards compatibility has a cost: no container metadata mentions
Auro-3D at all. The same trailer, three versions:

| Version | `ffprobe` | MediaInfo |
|---|---|---|
| Dolby Atmos | `Dolby TrueHD + Dolby Atmos` | TrueHD / Atmos |
| DTS:X | `DTS-HD MA + DTS:X` | DTS XLL X · "Objects" |
| **Auro-3D** | **`DTS-HD MA`** | **DTS XLL** |

MediaArea's [request for Auro-3D detection][mi] has been open and unfunded
for years. In practice the only signal anyone reads today is the track title
or a folder tag — and both are unreliable. In the library this was developed
against, one file sat in a folder named `Auro-3D`, with `Auro-3D` in its
filename, and contained **DTS:X**; another was genuinely Auro on both tracks
and said so nowhere.

[mi]: https://github.com/MediaArea/MediaInfoLib/issues/1471

## Install

Python 3.9+ and `ffmpeg`. No pip dependencies — the standard library only.

```console
$ git clone https://github.com/YOURNAME/auro3d-detector
$ python3 auro3d-detector/auro3d.py FILE
```

## Use

```console
$ auro3d.py FILE [--stream a:0] [--seconds 12] [--skip 20] [--json]
```

Exit status is `0` when Auro-3D is present, `1` when it is not. `--json`
emits the full analysis. As a library:

```python
from auro3d import analyse
r = analyse("movie.mkv", stream=5)
if r["present"]:
    print(r["carrier"], r["layout"])
```

It reads Blu-ray `.m2ts` inside a `BDMV/STREAM` folder directly. No remux.

## How it works

**Presence.** Each block opens with **sixteen consecutive 1-bits in bit 0**,
written at the same sample offset in *every* carrier channel, on a regular
sample grid at a constant phase.

```
Auro ch0:  0000 1111111111111111 0010      <- 16 ones, then a 0, then payload
Auro ch1:  0000 1111111111111111 0010         all channels, same instant
Auro ch2:  0000 1111111111111111 0000
DTS:X ch0: 0111 1010100100110000 0100      <- same samples, no structure
```

Three things together are what make it safe: the run is exactly 16 long, it
lands on the same sample in every channel, and it repeats on a fixed grid.
Any one channel can throw a long run of 1s by chance — a band-limited LFE
does it constantly — so the detector requires **at least two channels to
agree on one phase**. Without that filter, one DTS:X control produced 5,149
chance hits on its LFE alone.

**The grid is discovered, never assumed.** Values of 800, 960, 1000 and 1024
samples have all been measured, with 1000 *and* 1024 each appearing at both
48 kHz and 96 kHz. It is a per-stream property that does not follow the
sample rate, so a hard-coded value silently misses real discs.

**Layout.** Header bits 40–45, read in **bit planes 0, 1 and 2** on a channel
that carries no payload:

| bit 0 | bit 1 | bit 2 | layout |
|---|---|---|---|
| `101011` | `001001` | `001101` | Auro 9.1 |
| `101000` | `001010` | `001101` | Auro 10.1 |
| `101011` | `001010` | `001100` | Auro 11.1 |
| `101011` | `001011` | `001101` | Auro 13.1 |
| `101011` | `001011` | `001100` | Auro 11.1 (7+4) |

Bit 0 alone is not enough — 9.1 and 11.1 are identical there.

**Cost.** About a second of decoded audio is sufficient; the check runs in a
fraction of a second. Cheap enough to run on every lossless track at scan time.

## How this differs from Orua-D3

|  | this repo | [Orua-D3](https://github.com/almirus/Orua-D3) |
|---|---|---|
| Presence | 16-bit sync + multi-channel phase agreement | sync + **CRC16-CCITT validation** |
| Block size | discovered empirically from sync spacing | **read from the block header** |
| Layout | header bits 40–45 across bit planes 0–2, mapped by correlation | **ADOL bytecode, opcode `0x1E`** |
| Layout naming | `Auro 11.1` | `5.1_5H_1T` — the actual speaker complement |
| Basis | empirical correlation | an actual parse |

Two of those differences matter a lot. Their CRC is a principled integrity
check, which makes this repo's phase-agreement heuristic unnecessary rather
than merely redundant. And reading block size from the header is strictly
better than inferring it, which is what this repo does.

**Worth recording as a dead end:** CRC validation was attempted here and
failed — seven CCITT variants, all start offsets to 47, lengths to 223. The
reason is that Orua-D3 computes the CRC over **all three bytes of every 24-bit
sample** (with `& 0xFD` on the first byte of the first 16 samples), while the
search here covered spans of the *extracted LSB bitstream*. Wrong data domain;
no amount of searching would have found it.

## Confidence, stated honestly

**Presence detection is solid.** Every call it made was independently
confirmed by an Auro-3D-certified hardware decoder, in both directions,
across 29 Auro tracks and 18 controls.

**Layout is best-effort.** The mapping was *derived by correlation* against
streams labelled by a hardware decoder, then blind-tested on ten it had never
seen: nine valid trials, nine correct. It predicts well. **It is not a parse
of the format** — the block framing is not understood (see Dead ends), so
there is no guarantee it generalises to material outside the corpus below.

## What it does not do

- **Quad carriers.** Every channel carries payload, so no header-only channel
  exists and the field cannot be read. Presence still detects; layout returns
  `None` with a note.
- **Lossy tracks.** The marker lives in the sample values. It survives stream
  copy and lossless re-encode (FLAC verified) and is destroyed by any lossy
  transcode. This is a fact about the *file*, not a promise about a playback
  chain — and some playback chains destroy Auro before a decoder sees it.
- **Decode the height channels.** It identifies; it does not extract.

## Corpus

Two Auro-3D demonstration Blu-rays (175 streams, swept track-by-track), two
commercial UHD/BD remuxes, and one demo-trailer set. Controls: TrueHD Atmos,
AC-3, DTS:X, and DTS-HD MA / DTS-HD HRA films with no Auro layer. Ground
truth came from a StormAudio ISP Elite MK2 read over its TCP API — its
`ssp.stream` names the format outright and `ssp.format` gives the layout.

Discs are not redistributed here. `validate.py` runs the corpus if you have
comparable material.

## Dead ends, kept deliberately

Two things that look right and are not — recorded so the next person does not
spend the time:

- **"Which channels carry payload" does not give the layout.** A rule based on
  whether the *centre* channel carries survived seven predictions and
  seventeen decoder readings, then died: a stream whose centre channel never
  carries payload across four minutes reads as **Auro 11.1**. Every file it
  had been checked against happened to sit on the right side of a correlation
  that was not the mechanism.
- **CRC16-CCITT does not validate** over any contiguous span of bit 0 — seven
  variants, all start offsets to 47, lengths to 223, de-stuffed. Block framing
  remains unconfirmed, which is exactly why the layout mapping is empirical.

Also established along the way: **bit-stuffing is real.** Every 16th bit after
the sync is 0, in 200 of 200 blocks on a channel whose payload is otherwise
random — which is what makes the 16-bit sync unambiguous.

## Credit

The sync-word observation was arrived at independently here and by
[@cjee21](https://github.com/MediaArea/MediaInfoLib/issues/1471) in the
MediaInfo thread. The full format description — CRC, block header, ADOL
bytecode and the layout opcode — is [@almirus](https://github.com/almirus)'s
work in Orua-D3, published under an MIT-style attribution licence.

## Provenance

Everything here was derived by measurement from commercially purchased discs,
plus Auro's own published white papers and patent [US8620465][pat]. No SDK,
no NDA and no proprietary specification was consulted. That is deliberate: an
NDA-gated specification would have made this unpublishable.

[pat]: https://patents.google.com/patent/US8620465B2/en

## Trademarks

**AURO-3D®** is a registered trademark of GOERDYNAMICS BV; **AURO®** and
related marks are registered trademarks of NEWAURO BV.

**DTS®, DTS-HD®, DTS-HD Master Audio™ and DTS:X®** are trademarks or
registered trademarks of DTS, Inc. **Dolby®, Dolby Atmos® and Dolby
TrueHD™** are trademarks or registered trademarks of Dolby Laboratories.

This project is **not** affiliated with, endorsed by, or sponsored by any of
them. Every mark above is used only descriptively, to name the audio formats
this tool detects or distinguishes between. No trademark owner has reviewed
this work, and nothing here should be read as a statement by them about their
own formats.

## AI assistance

This project is written with AI assistance, and says so rather than leaving
it to be inferred.

## Licence

MIT. See [LICENSE](LICENSE).
