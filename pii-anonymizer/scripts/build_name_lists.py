"""One-time build step: export compact, offline name lists from the `names-dataset` package.

Run (needs the dev extras installed):  .venv/bin/python scripts/build_name_lists.py

Outputs (committed, loaded at runtime, no network or heavy dataset needed):
  src/pii_anonymizer/data/first_names.txt   casefolded first names
  src/pii_anonymizer/data/last_names.txt    casefolded surnames
  src/pii_anonymizer/data/ambiguous.txt     names that are also common English words
                                          (need extra context before being anonymized)
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from names_dataset import NameDataset

DATA_DIR = Path(__file__).resolve().parents[1] / "src" / "pii_anonymizer" / "data"
WEB2 = Path("/usr/share/dict/web2")

# A name is kept when its popularity rank in at least one country is within this cutoff.
FIRST_RANK_CUTOFF = 2500
LAST_RANK_CUTOFF = 4000
MIN_LEN = 2
# Names ranked this high in any country are never treated as ambiguous common words.
STRONG_RANK = 300

NAME_RE = re.compile(r"^[^\W\d_]+(?:['\u2019\-][^\W\d_]+)*$")


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def keep(names: dict, cutoff: int, best: dict[str, int]) -> set[str]:
    """Names popular enough (rank <= cutoff in some country); records each name's best rank in ``best``."""
    out: set[str] = set()
    for name, info in names.items():
        ranks = info.get("rank") or {}
        if not ranks or min(ranks.values()) > cutoff:
            continue
        if len(name) < MIN_LEN or not NAME_RE.match(name):
            continue
        folded = unicodedata.normalize("NFC", name).casefold()
        rank = min(ranks.values())
        for key in {folded, strip_accents(folded)}:
            out.add(key)
            best[key] = min(best.get(key, rank), rank)
    return out


# Extra common words that double as given names / surnames but are missing from web2.
EXTRA_AMBIGUOUS = """
will mark bill rose grant hunter art ray dawn faith hope joy summer autumn winter pat sue rob jack sandy
brook brooks guy don rich frank victor chase max rod wade bob pearl ruby amber iris lily daisy violet heather
holly ivy jasmine olive gene cash chip dean earl may june april august jan jun mar sat sun mon wed
bishop knight king prince duke baron major sergeant colonel captain judge mason carter taylor cooper
miller walker young long short little strong stone wood field rivers river lake hill hills park parks
white black brown green gray grey gold silver best sales service services design designs power
page paige case bell ford english french german irish welsh scott
""".split()


def stems(word: str) -> set[str]:
    out = {word}
    for suf in ("s", "es", "ing", "ed", "er", "ers"):
        if word.endswith(suf) and len(word) - len(suf) >= 3:
            out.add(word[: -len(suf)])
            out.add(word[: -len(suf)] + "e")
    return out


def common_words() -> set[str]:
    """Words that are ordinary English vocabulary (need extra context before being treated as names)."""
    from spacy.lang.en.stop_words import STOP_WORDS

    words = set(STOP_WORDS) | set(EXTRA_AMBIGUOUS)
    if WEB2.exists():
        words |= {ln.strip() for ln in WEB2.read_text(errors="ignore").splitlines() if ln.strip().islower()}
    return words


def main() -> None:
    nd = NameDataset()
    best: dict[str, int] = {}
    first = keep(nd.first_names, FIRST_RANK_CUTOFF, best)
    last = keep(nd.last_names, LAST_RANK_CUTOFF, best)
    words = common_words()
    forced = set(EXTRA_AMBIGUOUS)
    # A very popular name ("Jane", "Smith") is a name first, even if an old dictionary also lists it as a word.
    ambiguous = {
        n for n in (first | last)
        if n in forced or (stems(n) & words and best.get(n, 10**9) > STRONG_RANK)
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for fname, data in (("first_names.txt", first), ("last_names.txt", last), ("ambiguous.txt", ambiguous)):
        (DATA_DIR / fname).write_text("\n".join(sorted(data)) + "\n", encoding="utf-8")
        print(f"{fname}: {len(data)} entries")


if __name__ == "__main__":
    main()
