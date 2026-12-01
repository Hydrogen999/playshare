"""Builds app/data/words.txt.gz from a Hunspell en_US dictionary (stems + suffix rules).

    python tools/build_wordlist.py /usr/share/hunspell/en_US.dic /usr/share/hunspell/en_US.aff

Keeps lowercase a-z words of 3-12 letters, expands the suffix flags (plurals,
-ed, -ing, -er ...). The en_US dictionary is derived from SCOWL and is
distributed under a permissive licence (see its upstream README).
"""
import gzip
import re
import sys

dic, aff, out = sys.argv[1], sys.argv[2], (sys.argv[3] if len(sys.argv) > 3 else "app/data/words.txt.gz")

rules: dict[str, list[tuple[str, str, re.Pattern]]] = {}
for line in open(aff, encoding="utf-8"):
    p = line.split()
    if len(p) >= 5 and p[0] == "SFX" and p[1].isalpha() and p[2] not in ("Y", "N") or (len(p) >= 5 and p[0] == "SFX" and len(p) == 5 and p[2] != "Y" and p[2] != "N"):
        flag, strip, add, cond = p[1], p[2], p[3].split("/")[0], p[4]
        strip = "" if strip == "0" else strip
        add = "" if add == "0" else add
        rules.setdefault(flag, []).append((strip, add, re.compile(cond + "$")))

words = set()
for i, line in enumerate(open(dic, encoding="utf-8")):
    if i == 0:
        continue
    line = line.strip()
    if not line:
        continue
    stem, _, flags = line.partition("/")
    if not stem or not stem[0].islower():
        continue                      # proper nouns, numbers
    forms = {stem}
    for f in flags:
        for strip, add, cond in rules.get(f, ()):
            if cond.search(stem) and stem.endswith(strip):
                forms.add(stem[: len(stem) - len(strip)] + add)
    for w in forms:
        if re.fullmatch(r"[a-z]{3,12}", w):
            words.add(w)

with gzip.open(out, "wt", encoding="utf-8") as f:
    f.write("\n".join(sorted(words)))
print(len(words), "words ->", out)
