"""How each ASR writes the names of your people, on your own meetings.

No reference transcript exists, so this compares systems against each other:
for every DIR (with hyp.<system>.json runner payloads), it counts the words
that are names from the people catalog, and lists the places where one system
wrote a catalog name and another wrote something else at the same moment.
A near-miss spelling on the other side ("Callen" for "Calen") means the name
side is right; a common word ("call in") needs a listen.

  names_check.py NAMES_FILE DIR [DIR ...]     NAMES_FILE: comma-separated names
"""

from __future__ import annotations

import collections
import json
import sys
from difflib import SequenceMatcher
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_ami import normalize_tokens  # noqa: E402
from eval_bench import align  # noqa: E402


def words(payload: dict) -> list[tuple[str, float]]:
    out = []
    for s in payload["segments"]:
        for w in s.get("words") or []:
            mid = ((w.get("start") or s["start"]) + (w.get("end") or s["end"])) / 2
            out += [(t, mid) for t in normalize_tokens(w["word"])]
    return sorted(out, key=lambda w: w[1])


def main() -> None:
    names_file, dirs = Path(sys.argv[1]), [Path(d) for d in sys.argv[2:]]
    name_toks = {t for n in names_file.read_text().split(",") for t in normalize_tokens(n)
                 if len(t) >= 3}
    hits: collections.Counter = collections.Counter()
    diffs: dict[tuple[str, str], collections.Counter] = collections.defaultdict(collections.Counter)
    for d in dirs:
        hyps = {p.name[4:-5]: words(json.loads(p.read_text())) for p in sorted(d.glob("hyp.*.json"))}
        for sname, ws in hyps.items():
            hits[sname] += sum(1 for t, _ in ws if t in name_toks)
        names = sorted(hyps)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                # 60 s windows keep the alignment small; a cut can split a pair, rarely.
                end = max(hyps[a][-1][1] if hyps[a] else 0, hyps[b][-1][1] if hyps[b] else 0)
                for t0 in range(0, int(end) + 60, 60):
                    wa = [t for t, m in hyps[a] if t0 <= m < t0 + 60]
                    wb = [t for t, m in hyps[b] if t0 <= m < t0 + 60]
                    for x, y in align(wa, wb)[1]:
                        if wa[x] != wb[y] and (wa[x] in name_toks or wb[y] in name_toks):
                            diffs[(a, b)][(wa[x], wb[y])] += 1
    print("catalog-name words written by each system:")
    for s, n in hits.most_common():
        print(f"  {s:12s} {n}")
    for (a, b), c in sorted(diffs.items()):
        near = sum(n for (x, y), n in c.items()
                   if SequenceMatcher(None, x, y).ratio() >= 0.6)
        print(f"\n{a} vs {b}: {sum(c.values())} disagreements on a name "
              f"({near} are near-miss spellings)")
        for (x, y), n in c.most_common(14):
            print(f"  {n:3d}  {a}: {x:14s} {b}: {y}")


if __name__ == "__main__":
    main()
