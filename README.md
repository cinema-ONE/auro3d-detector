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
> This repository is a small, dependency-light detector (stdlib + ffmpeg,
> ~450 lines) that now implements the same method: block header parse, CRC
> validation, and the ADOL walk to opcode `0x1E`. Orua-D3 remains the
> reference and came first. What is this repo's own is a **validation corpus
> labelled by certified hardware** — Orua-D3 reproduces it exactly, 7 of 7 —
> and the `ChannelInputConfig` id to layout-name mapping below, which was
> established against that hardware rather than copied.

Detect **Auro-3D** in a lossless audio track, and read its channel layout —
from the file alone, with no licence, no SDK and no NDA.

```console
$ auro3d.py "Daylight (1996).mkv" --stream 5
Auro-3D  carrier 5.1  48000 Hz  layout Auro 11.1
  block 1000 samples (48.0/s), m=3, 8 CRC-valid blocks on ch0, ChannelInputConfig 50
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

**Presence.** Each block opens with **sixteen consecutive 1-bits in bit 0**.
The block's length is then read out of its first eight samples, and the block
is checked with **CRC16-CCITT computed over all three bytes of every 24-bit
sample** — with one bit normalised out (`& 0xFD`) in the first byte of the
first sixteen. A block either validates or it does not.

```
Auro ch0:  0000 1111111111111111 0010      <- 16 ones, then a 0, then payload
Auro ch1:  0000 1111111111111111 0010         all channels, same instant
Auro ch2:  0000 1111111111111111 0000
DTS:X ch0: 0111 1010100100110000 0100      <- same samples, no structure
```

That CRC is what makes the test safe. A sync alone is not enough — any one
channel throws long runs of 1s by chance, and one DTS:X control produced
5,149 of them on its LFE alone. Every one of those fails the CRC.

Measured on the corpus: **400 of 400 candidate blocks validate on every Auro
file, and 0 on every control.**

Block length is **read from the header**, not inferred. Values of 800, 960,
1000 and 1024 samples all occur, with 1000 *and* 1024 each appearing at both
48 kHz and 96 kHz — it does not follow the sample rate.

**Layout.** The layout is *not* a header field. It is an operand of
**opcode `0x1E` (`ChannelInputConfig`)** inside a small bytecode carried in
the block payload — at no fixed bit offset, emitted periodically rather than
every block. Reaching it means reading the multiplex parameter `m` from the
header, walking the block's fixed preamble, then decoding instructions until
`0x1E` appears.

The resulting id maps to a layout. Every row below was established against a
hardware decoder on this project's corpus:

| id | layout | confirmed on |
|---|---|---|
| 20 | Auro 8.0 | Demo Vol.2 stream 00013 |
| 30 | Auro 9.1 | three streams, two discs, 48 and 96 kHz |
| 40 | Auro 10.1 | Demo 2014 streams 00016, 00025 |
| 50 | Auro 11.1 | *Daylight (1996)* |
| 54 | Auro 11.1 (7+4) | Demo 2014 stream 00079 |
| 62 | Auro 13.1 | *DragonHeart (1996)*, Trinnov trailer |

An id outside that table reports `layout: null` and the raw id, rather than
guessing.

**Cost.** About two seconds of decoded audio is sufficient. Measured
**0.13 s** wall clock including the ffmpeg call at `--seconds 2`, and 0.19 s
for a negative, which is the worst case because it scans every channel before
giving up. Cheap enough to run on every lossless track at scan time.

## How this differs from Orua-D3

|  | this repo | [Orua-D3](https://github.com/almirus/Orua-D3) |
|---|---|---|
| Presence | sync + **CRC16-CCITT validation** *(adopted from Orua-D3)* | sync + CRC16-CCITT validation |
| Block size | **read from the block header** *(adopted from Orua-D3)* | read from the block header |
| Layout | ADOL bytecode, opcode `0x1E` *(same method)* | ADOL bytecode, opcode `0x1E` |
| Layout naming | `Auro 11.1`, from our own hardware-confirmed id map | `5.1_5H_1T` — the speaker complement, from a fuller table |
| Layout coverage | six ids confirmed here, **plus Orua-D3's tables as a marked fallback** | a far larger table |

Layout names come in **two tiers**. Tier 1 is this repo's own six ids,
confirmed against hardware and reported with no caveat. Tier 2 — added once
Orua-D3 went MIT — falls back to their decoder tables (id → layout mask →
speaker complement, aliases included) for ids this project has not verified;
those report a derived friendly name **with an explicit provenance marker**
(`layout Auro 11.1 [per Orua-D3, unverified]`, `layout_source:
"orua-d3-table"` in the JSON).

A hardware-confirmed id and an unverified one, side by side (both lines are
real detector output on Daylight's Auro track -- the second produced by
suppressing the tier-1 entry, since every id in this corpus happens to be a
confirmed one):

```console
Auro-3D  carrier 5.1  48000 Hz  layout Auro 11.1
Auro-3D  carrier 5.1  48000 Hz  layout Auro 11.1 [per Orua-D3, unverified]
```

`--json` carries the distinction in fields, and now names the speaker
complement for every id Orua-D3's tables know, confirmed or not:

```json
{
  "present": true,
  "layout": "Auro 11.1",
  "layout_source": "hardware-verified",
  "layout_complement": "5.1_5H_1T",
  "layout_note": null,
  "config_id": 50,
  "carrier": "5.1",
  "sample_rate": 48000
}
```

For a tier-2 id, `layout_source` is `"orua-d3-table"` and `layout_note`
spells out the provenance: `"id 53 named via Orua-D3's decoder tables
(MIT); not confirmed against hardware by this project"`. The derivation (mains + heights + top, LFE
after the dot) reproduces all six hardware-confirmed names exactly, which is
the cross-check that makes the fallback responsible; complements it cannot
honestly Auro-name (`_no_C` variants, no height layer, `NHK_22.2`-style
specials) are reported as the complement string itself. Ids known to
neither tier still report unknown with the raw id.

**Worth recording as a dead end:** CRC validation was attempted here and
failed — seven CCITT variants, all start offsets to 47, lengths to 223. The
reason is that Orua-D3 computes the CRC over **all three bytes of every 24-bit
sample** (with `& 0xFD` on the first byte of the first 16 samples), while the
search here covered spans of the *extracted LSB bitstream*. Wrong data domain;
no amount of searching would have found it.

## Confidence, stated honestly

**Presence detection is solid**, and now rests on a CRC rather than on a
statistical argument. Every call it made was independently confirmed by an
Auro-3D-certified hardware decoder, in both directions, across 29 Auro tracks
and 18 controls.

**Layout is now parsed, not inferred.** The value comes from the format's own
`ChannelInputConfig` operand. What remains empirical is only the *naming* —
which id corresponds to which Auro layout — and each of the six ids above was
confirmed against a hardware decoder. An unknown id is reported as unknown.

## What it does not do

- **Lossy tracks.** The marker lives in the sample values. It survives stream
  copy and lossless re-encode (FLAC verified) and is destroyed by any lossy
  transcode. This is a fact about the *file*, not a promise about a playback
  chain — and some playback chains destroy Auro before a decoder sees it.
- **Promise that a player keeps it.** A player that decodes the track must
  leave the samples untouched. Measured with libmpv decoding *DragonHeart*'s
  DTS-HD MA (Auro 13.1): `video-sync=audio` kept 47.6 valid blocks a second,
  while `display-resample`, which nudges the audio speed through a resampler,
  left none after the first two seconds. Kodi's "Sync playback to display"
  should behave the same (not measured). Bitstreaming to a receiver is
  unaffected; the path after the player was not measured.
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
  carries payload across four minutes reads as **Auro 11.1**.
- **A fixed-offset header field looked like the answer and was not the
  mechanism.** Bits 40–45 across three bit planes separated all five layouts
  on the corpus and blind-tested 9 of 9 — but the layout is really an operand
  inside a bytecode at no fixed offset. The field correlated because the
  preamble ahead of the instructions is stable, not because it *is* the
  layout. It has been replaced by the actual walk.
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
work in Orua-D3, published under the MIT licence (a LICENSE file was
added on 2026-08-22, kindly answering our request in Orua-D3 issue #1 --
before that, its readme granted attribution-style use of the description).

## Provenance

Everything here was derived by measurement from publicly available discs,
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
