"""Personal note discovery and named study data for the reader."""

import json
from typing import NamedTuple

import bundles
from library import scopes
from refs import label


class Note(NamedTuple):
    k: int
    version: str
    body: str

    @property
    def reference(self):
        return f"{label(self.k)} [{self.version}]"

    def matches(self, phrase):
        return phrase in " ".join(f"{self.reference} {self.body}".casefold().split())


def personal_notes(db, path, scope):
    limits = scopes(scope)
    if not path.name:
        return []
    folder = bundles.notes_path(path)
    if not folder.is_dir():
        return []
    notes = []
    for file in folder.iterdir():
        if not bundles.NOTE_NAME.fullmatch(file.name) or file.is_symlink() or not file.is_file():
            continue
        key, version = file.stem.split("-", 1)
        k = int(key)
        if not any(lo <= k <= hi for lo, hi in limits):
            continue
        row = db.execute(
            "SELECT version,text FROM verses WHERE version=? AND k=?", (version, k)
        ).fetchone()
        if row is None:
            continue
        version, text = row
        try:
            content = file.read_bytes()
        except FileNotFoundError:
            continue
        if bundles.has_note(content, version, k, text):
            body = content.decode("utf-8", errors="replace").strip()
            header = f"{label(k)} [{version}] {text}".strip()
            if body.startswith(header + "\n"):
                body = body[len(header):].strip()
            notes.append(Note(k, version, body))
    return sorted(notes, key=lambda note: (note.k, note.version.casefold()))


def named_entries(db, kind):
    prefix = kind + ":"
    return [
        key[len(prefix):]
        for (key,) in db.execute(
            "SELECT key FROM settings WHERE key LIKE ? ORDER BY key COLLATE NOCASE, key",
            (prefix + "%",),
        )
    ]


def read_entry(db, kind, name):
    row = db.execute(
        "SELECT value FROM settings WHERE key=?", (f"{kind}:{name}",)
    ).fetchone()
    return json.loads(row[0]) if row else None


def write_entry(db, kind, name, data):
    if not name.strip():
        raise ValueError(f"Name required for {kind}")
    db.execute(
        "INSERT OR REPLACE INTO settings VALUES (?, ?)",
        (f"{kind}:{name}", json.dumps(data, ensure_ascii=False)),
    )


def append_verses(db, name, rows):
    with db:
        db.execute("BEGIN IMMEDIATE")
        before = read_entry(db, "verse-list", name) or []
        verses = list(dict.fromkeys(tuple(row) for row in [*before, *rows]))
        if not verses:
            raise ValueError("No verses selected")
        write_entry(db, "verse-list", name, verses)
    return len(verses) - len(before)


def verse_list(db, name):
    rows = read_entry(db, "verse-list", name)
    if rows is None:
        raise ValueError(f"Unknown verse list {name!r}")
    return [tuple(row) for row in rows]


def change_verse_list(db, name, verse, movement):
    with db:
        db.execute("BEGIN IMMEDIATE")
        rows = verse_list(db, name)
        if verse not in rows:
            raise ValueError("Verse was already removed from the list")
        index = rows.index(verse)
        if movement:
            target = max(0, min(len(rows) - 1, index + movement))
            rows[index], rows[target] = rows[target], rows[index]
        else:
            rows.pop(index)
            target = max(0, min(index, len(rows) - 1))
        write_entry(db, "verse-list", name, rows)
    return rows, target


def list_markdown(db, name):
    lines = [f"# {name}"]
    for k, version in verse_list(db, name):
        row = db.execute(
            "SELECT text FROM verses WHERE version=? AND k=?", (version, k)
        ).fetchone()
        text = row[0] if row else "[unavailable in this library]"
        lines.append(f"**{label(k)} [{version}]** {text}")
    return "\n\n".join(lines) + "\n"
