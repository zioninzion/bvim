"""Offline word pronunciations imported from the ATLCS compact dictionary."""

import json
import re
import unicodedata
from pathlib import Path

RESOURCE = "atlcs-pronunciations"
# Reference-sensitive homographs use the same contexts as ATLCS.
NAME_REFERENCES = {
    "beer": r"(Numbers 21:16|Judges 9:21|Joshua 19:8)",
    "core": r"Jude 1:11",
    "hen": r"Zechariah 6:14",
    "iron": r"Joshua 19:38",
    "job": r"(Job \d+:\d+|Genesis 46:13|Ezekiel 14:(14|20)|James 5:11)",
    "lot": r"(Genesis \d+:\d+|Deuteronomy 2:(9|19)|Psalms 83:8|Luke 17:(28|29|32)|2 Peter 2:[78])",
    "mark": r"(Acts (12:(12|25)|13:(5|13)|15:3[7-9])|Colossians 4:10|2 Timothy 4:11|Philemon 1:24|1 Peter 5:13|Mark 16:8)",
    "no": r"(Jeremiah 46:25|Ezekiel 30:1[4-6]|Nahum 3:8)",
    "nod": r"Genesis 4:16",
    "put": r"(Genesis 10:6|1 Chronicles 1:8|Isaiah 66:19|Jeremiah 46:9|Ezekiel (27:10|30:5|38:5)|Nahum 3:9)",
    "ram": r"(Ruth 4:19|1 Chronicles 2:(9|10|25|27)|Job 32:2|Matthew 1:[34]|Luke 3:33)",
    "shamed": r"1 Chronicles 8:12",
    "sin": r"(Exodus (16:1|17:1)|Numbers 33:1[12]|Ezekiel 30:1[56])",
    "so": r"2 Kings 17:4",
    "token": r"1 Chronicles 4:32",
}

COMMON = set("age dies her mane one rages sale save seen side sores sue thou".split())
PUNCTUATION = str.maketrans({"’": "'", "‐": "-", "‑": "-"})
WORD = re.compile(r"[^\W\d_]+(?:['’‐‑-][^\W\d_]+)*")


def normalize(value):
    return " ".join(unicodedata.normalize("NFC", value).casefold().translate(PUNCTUATION).split())


def install(db, path):
    entries = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(entries, list) or not entries:
        raise ValueError("Expected the ATLCS bible-pronunciations.json headword list")
    readings = {}
    for entry in entries:
        if not (isinstance(entry, list) and len(entry) == 2 and isinstance(entry[0], str)
                and entry[0].strip() and isinstance(entry[1], list) and entry[1]
                and all(isinstance(v, str) and v.strip() for v in entry[1])):
            raise ValueError("Invalid pronunciation dictionary entry")
        variants = readings.setdefault(normalize(entry[0]), {})
        variants.update(dict.fromkeys(v.strip() for v in entry[1]))
    with db:
        db.execute("BEGIN IMMEDIATE")
        source = "ATLCS · " + Path(path).name
        existing = db.execute("SELECT source FROM resources WHERE id=?", (RESOURCE,)).fetchone()
        if existing:
            if not existing[0].startswith("ATLCS · ") or db.execute(
                "SELECT 1 FROM entries WHERE resource=? AND kind!='pronunciation' LIMIT 1",
                (RESOURCE,),
            ).fetchone():
                raise ValueError(f"Resource ID {RESOURCE} is already in use")
            db.execute("DELETE FROM entries WHERE resource=?", (RESOURCE,))
            db.execute("UPDATE resources SET source=? WHERE id=?", (source, RESOURCE))
        else:
            db.execute("INSERT INTO resources VALUES(?,?,?)", (RESOURCE, source, "User supplied"))
        db.executemany("INSERT INTO entries VALUES(?,?,?,?)", (
            (RESOURCE, term, "pronunciation", " / ".join(variants))
            for term, variants in readings.items()
        ))
    return len(readings)


def in_context(key, match, reference, text):
    if key in COMMON:
        return False
    before = text[:match.start()]
    if key == "he":
        return bool(re.search(r"(?:ה|×\u0094)\s+$", before))
    if key == "sin" and re.search(r"(?:שׂ|×©×\u0082|×\u0082×©)\s+$", before):
        return True
    if key == "on":
        return match[0] == "On" and (
            re.search(r"\bpriest (?:of|at)\s+$", before, re.I) or
            re.match(r",?\s+(?:(?:the\s+)?son of Peleth\b|and (?:of )?Pi[- ]beseth\b)",
                     text[match.end():], re.I)
        )
    pattern = NAME_REFERENCES.get(key)
    return pattern is None or match[0][0].isupper() and re.fullmatch(pattern, reference)


def selected(db, text, reference, index):
    """Find the longest matching headword covering the selected whitespace token."""
    if not db.execute("SELECT 1 FROM resources WHERE id=?", (RESOURCE,)).fetchone():
        return []
    text = unicodedata.normalize("NFC", text)
    token = list(re.finditer(r"\S+", text))[index]
    words = list(WORD.finditer(text))
    result = []
    i = 0
    while i < len(words) and words[i].start() < token.end():
        word = words[i]
        key = normalize(word[0])
        if key == "cherub" and reference in {"Ezra 2:59", "Nehemiah 7:61"}:
            key = "cherub (place)"
        # The primary key bounds the lookup to this word and its phrase entries.
        nearby = dict(db.execute(
            "SELECT term,body FROM entries WHERE resource=? AND "
            "(term=? OR (term>=? AND term<?)) AND kind='pronunciation'",
            (RESOURCE, key, key + " ", key + "!"),
        ))
        last = i
        reading = nearby.get(key) if in_context(key, word, reference, text) else None
        longest = max((len(term.split()) for term in nearby), default=1)
        for j in range(i + 1, min(len(words), i + longest)):
            if not text[words[j-1].end():words[j].start()].isspace():
                break
            phrase = normalize(text[word.start():words[j].end()])
            if phrase in nearby:
                last, reading = j, nearby[phrase]
        if reading and words[last].end() > token.start():
            result.append((text[word.start():words[last].end()], reading))
        i = last + 1
    return result
