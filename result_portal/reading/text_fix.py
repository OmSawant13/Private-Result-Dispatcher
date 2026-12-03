"""text_fix.py — generic OCR clean-ups for names and IDs. No knowledge of any particular sheet."""

import re
from difflib import SequenceMatcher

# Unicode look-alikes OCR engines emit for Latin capitals (Cyrillic and Greek).
CONFUSABLES = str.maketrans({
    "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H", "О": "O", "Р": "P", "С": "C", "Т": "T",
    "Х": "X", "У": "Y", "І": "I", "Ј": "J", "Ѕ": "S", "Л": "L", "Ь": "B", "Д": "D", "Г": "G", "П": "N",
    "Α": "A", "Β": "B", "Ε": "E", "Ζ": "Z", "Η": "H", "Ι": "I", "Κ": "K", "Μ": "M", "Ν": "N", "Ο": "O",
    "Ρ": "P", "Τ": "T", "Υ": "Y", "Χ": "X",
    "а": "A", "в": "B", "е": "E", "к": "K", "м": "M", "н": "H", "о": "O", "р": "P", "с": "C", "т": "T", "х": "X", "у": "Y",
})

# Letters that OCR produces in place of digits
DIGIT_LOOKALIKE = str.maketrans({"O": "0", "D": "0", "Q": "0", "U": "0", "I": "1", "L": "1", "|": "1", "!": "1",
                                 "J": "1", "S": "5", "Z": "2", "B": "8", "G": "6", "T": "7", "A": "4"})

NAME_OK = re.compile(r"^[A-Z][A-Z .'-]*$")


def latin(text: str) -> str:
    return str(text or "").translate(CONFUSABLES)


def clean_name(text: str) -> str:
    return re.sub(r"\s+", " ", latin(text).upper()).strip()


def name_is_odd(name: str) -> bool:
    """True when a name holds characters that are never part of a name (OCR debris)."""
    return bool(name) and not NAME_OK.match(name)


def similar(a: str, b: str) -> float:
    a, b = re.sub(r"[^A-Z]", "", clean_name(a)), re.sub(r"[^A-Z]", "", clean_name(b))
    return SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def clean_id(text: str) -> str:
    return re.sub(r"[\s]", "", latin(text).upper())


def digits_candidate(text: str) -> str:
    """For an ID column that is all digits: map look-alike letters to digits, drop debris."""
    return re.sub(r"[^0-9]", "", clean_id(text).translate(DIGIT_LOOKALIKE))


def learn_confusions(read_sets: list) -> tuple[dict, set]:
    """Learn this sheet's own OCR confusions from cells that were read more than once.

    read_sets: [[read1, read2, ...], ...]. Reads of equal length are compared position by position.
    Returns (punct_map, letter_pairs):
      punct_map    non-letter -> the letter it stands for, when one letter clearly dominates
                   (>= 3 sightings, >= 80 %), e.g. ')' -> 'J' on a sheet whose J looks like ')'.
      letter_pairs letter pairs that readers mix up on this sheet (>= 2 sightings), e.g. {'I','J'}.
                   A name whose reads differ on such a pair is never auto-accepted."""
    from collections import Counter, defaultdict
    punct = defaultdict(Counter)
    letters = Counter()
    for reads in read_sets:
        reads = [r for r in dict.fromkeys(reads) if r]
        for i in range(len(reads)):
            for j in range(i + 1, len(reads)):
                a, b = reads[i], reads[j]
                if len(a) != len(b):
                    continue
                diff = [(x, y) for x, y in zip(a, b) if x != y]
                if not diff or len(diff) > 3:
                    continue
                for x, y in diff:
                    if x.isalpha() and y.isalpha():
                        letters[frozenset((x, y))] += 1
                    elif x.isalpha() and not y.isalpha() and y != " ":
                        punct[y][x] += 1
                    elif y.isalpha() and not x.isalpha() and x != " ":
                        punct[x][y] += 1
    pmap = {}
    for p, cnt in punct.items():
        letter, n = cnt.most_common(1)[0]
        if sum(cnt.values()) >= 3 and n >= 0.8 * sum(cnt.values()):
            pmap[p] = letter
    return pmap, {pair for pair, n in letters.items() if n >= 2}


def apply_punct_map(text: str, pmap: dict) -> str:
    """Inside a word, replace a learned look-alike symbol by its letter (names never hold symbols)."""
    return "".join(pmap.get(ch, ch) if not ch.isalpha() and ch not in " .'-" else ch for ch in text)


def risky_difference(a: str, b: str, letter_pairs: set) -> bool:
    """True when two equal-length reads differ on a letter pair this sheet is known to confuse."""
    return len(a) == len(b) and any(x != y and frozenset((x, y)) in letter_pairs for x, y in zip(a, b))
