#!/usr/bin/env python3
"""Run auro3d.py over a corpus and report matches against known answers.

The discs are not redistributable, so the corpus lives in a TSV you supply:

    # path <TAB> stream <TAB> expected
    /discs/demo/BDMV/STREAM/00008.m2ts	1	Auro 9.1
    /movies/Daylight.mkv	5	Auro 11.1
    /movies/SomeFilm.mkv	1	none

"none" means no Auro-3D is expected. Lines starting with # are ignored.

    python3 validate.py corpus.tsv
"""
import sys
from auro3d import analyse


def main(argv):
    if len(argv) != 2:
        print(__doc__)
        return 2
    ok = bad = 0
    for raw in open(argv[1]):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            print(f"  SKIP  malformed: {line}")
            continue
        path, stream, expected = parts[0], parts[1], parts[2].strip()
        r = analyse(path, stream)
        got = (r.get("layout") or ("Auro-3D" if r["present"] else "none"))
        hit = (got == expected) or (not r["present"] and expected == "none")
        ok, bad = (ok + 1, bad) if hit else (ok, bad + 1)
        print(f"  {'ok  ' if hit else 'MISS'}  expected {expected:<18} "
              f"got {got:<18} {path.split('/')[-1]}")
    print(f"\n{ok} matched, {bad} missed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
