"""Portable library backups and data transfers."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime
from itertools import chain
from pathlib import Path
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED

import library
from refs import label

SCOPES = ("full", "personal", "resources")
FORMAT = 1
NOTE_NAME = re.compile(r"[0-9]+-[\w.-]+\.txt")
SHA256 = re.compile(r"[0-9a-f]{64}")
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}\+00:00")


def library_path(db):
    name = db.execute("PRAGMA database_list").fetchone()[2]
    if not name:
        raise ValueError("Bundles require a library file")
    return Path(name)


def notes_path(path):
    return path.with_suffix(path.suffix + ".notes")


def note_file(path, version, k):
    return notes_path(path) / f"{k}-{version}.txt"


def has_note(content, version, k, text):
    value = content.decode("utf-8", errors="replace").strip()
    return bool(value) and value != f"{label(k)} [{version}] {text}".strip()


def _copy_rows(destination, table, rows):
    rows = iter(rows)
    first = next(rows, None)
    if first is None:
        return
    values = ",".join("?" for _ in first)
    destination.executemany(
        f"INSERT INTO {table} VALUES({values})", chain((first,), rows)
    )


def _select_resources(db, identifiers):
    editions = {name.casefold(): name for (name,) in db.execute("SELECT name FROM editions")}
    studies = {name for (name,) in db.execute("SELECT id FROM resources")}
    sources = {name for (name,) in db.execute("SELECT name FROM lex_sources")}
    if not identifiers:
        return set(editions.values()), studies, sources

    selected_editions, selected_studies, selected_sources = set(), set(), set()
    catalogs = (
        ("edition", set(editions.values()), selected_editions),
        ("study", studies, selected_studies),
        ("lexicon", sources, selected_sources),
    )
    for item in identifiers:
        kind, sep, name = item.partition(":")
        if not sep:
            kind, name = "", kind
        matches = [
            (found, selected)
            for key, available, selected in catalogs
            if not kind or key == kind
            for found in [editions.get(name.casefold()) if key == "edition" else name]
            if found in available
        ]
        if len(matches) != 1:
            raise ValueError(f"Unknown or ambiguous resource {item!r}; use edition:, study: or lexicon:")
        found, selected = matches[0]
        selected.add(found)

    for resource in selected_studies:
        selected_editions.update(
            version for (version,) in db.execute(
                "SELECT version FROM links WHERE resource=? UNION "
                "SELECT version FROM lex_alignments WHERE resource=?", (resource, resource)
            )
        )
        selected_sources.update(
            source for (source,) in db.execute(
                "SELECT DISTINCT t.source FROM lex_alignments a "
                "JOIN lex_tokens t ON t.id=a.token WHERE a.resource=?", (resource,)
            )
        )
    return selected_editions, selected_studies, selected_sources


def _copy_resources(source, db, identifiers=()):
    editions, studies, sources = _select_resources(source, identifiers)
    for name in sorted(editions):
        row = source.execute("SELECT * FROM editions WHERE name=?", (name,)).fetchone()
        existing = db.execute(
            "SELECT name,digest FROM editions WHERE name=?", (name,)
        ).fetchone()
        if existing:
            if existing[1] != row[3]:
                raise ValueError(f"Edition {name} conflicts with the installed edition")
            continue
        _copy_rows(db, "editions", (row,))
        _copy_rows(db, "verses", source.execute("SELECT * FROM verses WHERE version=?", (name,)))
        db.execute("INSERT OR IGNORE INTO settings VALUES('default',?)", (name,))

    offsets = {
        table: db.execute(f"SELECT coalesce(max(id),0) FROM {table}").fetchone()[0]
        for table in ("lex_lemmas", "lex_grammar", "lex_tokens")
    }
    lemmas, grammar, tokens = (offsets[t] for t in ("lex_lemmas", "lex_grammar", "lex_tokens"))
    new_sources = set()
    for name in sorted(sources):
        row = source.execute("SELECT * FROM lex_sources WHERE name=?", (name,)).fetchone()
        existing = db.execute("SELECT digest FROM lex_sources WHERE name=?", (name,)).fetchone()
        if existing:
            if existing[0] != row[3]:
                raise ValueError(f"Lexicon {name} conflicts with the installed source")
            continue
        new_sources.add(name)
        _copy_rows(db, "lex_sources", (row,))
        for table in ("lex_verses", "lex_definitions"):
            _copy_rows(db, table, source.execute(f"SELECT * FROM {table} WHERE source=?", (name,)))
        for table, offset in (("lex_lemmas", lemmas), ("lex_grammar", grammar)):
            rows = source.execute(f"SELECT * FROM {table} WHERE source=?", (name,))
            _copy_rows(db, table, ((row[0] + offset, *row[1:]) for row in rows))
        rows = source.execute(
            "SELECT c.* FROM lex_categories c JOIN lex_grammar g ON g.id=c.grammar WHERE g.source=?",
            (name,),
        )
        _copy_rows(db, "lex_categories", ((category, gid + grammar) for category, gid in rows))
        rows = source.execute("SELECT * FROM lex_tokens WHERE source=?", (name,))
        _copy_rows(db, "lex_tokens", (
            (row[0] + tokens, *row[1:9], row[9] + lemmas, row[10] + grammar, *row[11:])
            for row in rows
        ))
        rows = source.execute(
            "SELECT n.* FROM lex_numbers n JOIN lex_tokens t ON t.id=n.token WHERE t.source=?",
            (name,),
        )
        _copy_rows(db, "lex_numbers", ((tid + tokens, number) for tid, number in rows))

    kept = []
    for name in sorted(studies):
        if db.execute("SELECT 1 FROM resources WHERE id=?", (name,)).fetchone():
            kept.append(name)
            continue
        _copy_rows(db, "resources", source.execute("SELECT * FROM resources WHERE id=?", (name,)))
        _copy_rows(db, "entries", source.execute("SELECT * FROM entries WHERE resource=?", (name,)))
        _copy_rows(db, "links", source.execute("SELECT * FROM links WHERE resource=?", (name,)))
        rows = source.execute(
            "SELECT a.resource,a.version,a.digest,a.k,a.position,a.surface,t.id,t.source,t.token_id "
            "FROM lex_alignments a JOIN lex_tokens t ON t.id=a.token WHERE a.resource=?",
            (name,),
        )
        for *alignment, tid, corpus, token_id in rows:
            if corpus in new_sources:
                target = tid + tokens
            else:
                (target,) = db.execute(
                    "SELECT id FROM lex_tokens WHERE source=? AND token_id=?", (corpus, token_id)
                ).fetchone() or (None,)
                if target is None:
                    raise ValueError(f"Missing alignment token {token_id} in {corpus}")
            db.execute("INSERT INTO lex_alignments VALUES(?,?,?,?,?,?,?)", (*alignment, target))
    return kept


def _file_digest(path):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest()


def _write_note(archive, members, name, content):
    archive.writestr(name, content)
    members[name] = hashlib.sha256(content).hexdigest()


def _export_personal(db, path, archive, manifest):
    records = {}
    for k, version, stamp in library.bookmarks(db):
        records[(version, k)] = {"bookmarked_at": stamp}
    folder = notes_path(path)
    if folder.is_dir():
        for file in sorted(folder.iterdir()):
            if file.is_symlink() or not file.is_file() or not NOTE_NAME.fullmatch(file.name):
                continue
            verse, version = file.stem.split("-", 1)
            k = int(verse)
            row = db.execute(
                "SELECT version,text FROM verses WHERE version=? AND k=?", (version, k)
            ).fetchone()
            if row is None:
                continue
            content = file.read_bytes()
            if not has_note(content, row[0], k, row[1]):
                continue
            member = f"notes/{len(manifest['files'])}.txt"
            _write_note(archive, manifest["files"], member, content)
            records.setdefault((row[0], k), {})["note"] = member
    for (version, k), fields in sorted(records.items()):
        digest, = db.execute("SELECT digest FROM editions WHERE name=?", (version,)).fetchone()
        manifest["items"].append({"edition": version, "digest": digest, "verse": k, **fields})


def export_bundle(db, target=None, scope="full", identifiers=()):
    if scope not in SCOPES or (identifiers and scope != "resources"):
        raise ValueError("Resource selection requires the resources scope")
    if not target:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        target = f"bvim-{scope}-{stamp}.zip"
    target = Path(target).expanduser()
    if target.suffix.lower() != ".zip":
        target = target.with_name(target.name + ".zip")
    path = library_path(db)
    manifest = {"format": FORMAT, "scope": scope, "files": {}, "items": []}
    with tempfile.TemporaryDirectory(dir=target.parent) as directory:
        temporary = Path(directory)
        output = temporary / "bundle.zip"
        snapshot = temporary / "library.db"
        with closing(sqlite3.connect(snapshot)) as copy:
            db.backup(copy)
        with ZipFile(output, "w", ZIP_DEFLATED) as archive:
            if scope == "personal":
                with closing(library.connect(snapshot)) as copy:
                    _export_personal(copy, path, archive, manifest)
            else:
                if scope == "resources":
                    payload = temporary / "resources.db"
                    with (
                        closing(library.connect(snapshot)) as copy,
                        closing(library.connect(payload)) as resource_db,
                        resource_db,
                    ):
                        _copy_resources(copy, resource_db, identifiers)
                else:
                    payload = snapshot
                    folder = notes_path(path)
                    if folder.is_dir():
                        for file in sorted(folder.iterdir()):
                            if file.is_file() and not file.is_symlink() and NOTE_NAME.fullmatch(file.name):
                                _write_note(archive, manifest["files"], f"notes/{file.name}", file.read_bytes())
                archive.write(payload, "library.db")
                manifest["files"]["library.db"] = _file_digest(payload)
            archive.writestr("manifest.json", json.dumps(manifest, indent=2))
        output.chmod(0o600)
        try:
            os.link(output, target)
        except FileExistsError as error:
            raise ValueError(f"Bundle already exists: {target}") from error
    return f"Exported {scope} bundle to {target}"


def _manifest(archive):
    names = archive.namelist()
    if len(names) != len(set(names)) or "manifest.json" not in names:
        raise ValueError("Invalid bundle member list")
    with archive.open("manifest.json") as stream:
        raw = stream.read(16 * 1024 * 1024 + 1)
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("Bundle manifest is too large")
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("format") != FORMAT or data.get("scope") not in SCOPES:
        raise ValueError("Unsupported bundle format")
    files, items = data.get("files"), data.get("items")
    if not isinstance(files, dict) or not isinstance(items, list):
        raise ValueError("Invalid bundle manifest")
    if set(names) != {"manifest.json", *files}:
        raise ValueError("Bundle members do not match the manifest")
    for name, digest in files.items():
        note = name.startswith("notes/") and name.endswith(".txt") and name.count("/") == 1
        if not (name == "library.db" or note) or not isinstance(digest, str) or not SHA256.fullmatch(digest):
            raise ValueError("Invalid bundle member")
    if (data["scope"] == "personal") == ("library.db" in files):
        raise ValueError("Invalid library snapshot")
    if data["scope"] == "resources" and set(files) != {"library.db"}:
        raise ValueError("Invalid resource bundle members")
    return data


def _stage_members(archive, manifest, directory):
    paths = {}
    for index, (member, expected) in enumerate(manifest["files"].items()):
        target = directory / f"member-{index}"
        with archive.open(member) as source, target.open("xb") as output:
            shutil.copyfileobj(source, output)
        if _file_digest(target) != expected:
            raise ValueError(f"Checksum mismatch for {member}")
        paths[member] = target
    return paths


def _read_snapshot(path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        version, = db.execute("PRAGMA user_version").fetchone()
        current = library.SCHEMA_VERSION
        if version != current:
            raise ValueError(f"Snapshot schema {version} requires the matching BVim version ({current} here)")
        tables = {
            name for name, declaration in db.execute(
                "SELECT name,sql FROM sqlite_master WHERE type='table'"
            )
            if declaration and declaration.upper().startswith("CREATE TABLE ")
        }
        expected_tables = set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", library.SCHEMA))
        if not expected_tables | {"bookmarks"} <= tables:
            raise ValueError("Snapshot is missing a library table")
        if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("Snapshot failed the SQLite integrity check")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Snapshot has broken resource references")
        return db
    except BaseException:
        db.close()
        raise


def _restore_full(source, paths, target, dry_run):
    if target is None:
        raise ValueError("Full restore requires a new library path (--into FILE)")
    target = Path(target).expanduser()
    folder = notes_path(target)
    if target.exists() or folder.exists():
        raise ValueError(f"Restore destination or notes already exist: {target}")
    for member in paths.keys() - {"library.db"}:
        if not NOTE_NAME.fullmatch(member.removeprefix("notes/")):
            raise ValueError("Invalid note filename in full bundle")
    if dry_run:
        return [f"Can restore full library to {target}"]
    with tempfile.TemporaryDirectory(dir=target.parent) as directory:
        temp = Path(directory)
        snapshot = temp / "restored.db"
        with closing(library.connect(snapshot)) as restored, restored:
            _copy_resources(source, restored)
            restored.execute("DELETE FROM settings")
            for table in ("settings", "marks", "bookmarks"):
                _copy_rows(restored, table, source.execute(f"SELECT * FROM {table}"))
        snapshot.chmod(0o600)
        copied_notes = False
        try:
            if len(paths) > 1:
                folder.mkdir(mode=0o700)
                copied_notes = True
                for member, staged in paths.items():
                    if member != "library.db":
                        dest = folder / member.removeprefix("notes/")
                        with staged.open("rb") as src, dest.open("xb") as out:
                            shutil.copyfileobj(src, out)
                        dest.chmod(0o600)
            os.link(snapshot, target)
        except BaseException:
            if copied_notes:
                shutil.rmtree(folder)
            raise
    return [f"Restored full library to {target}"]


def _find_verse(db, edition, digest, k):
    rows = db.execute(
        "SELECT e.name,v.text FROM editions e JOIN verses v ON v.version=e.name "
        "WHERE e.digest=? AND v.k=? ORDER BY e.name", (digest, k)
    ).fetchall()
    named = next((row for row in rows if row[0].casefold() == edition.casefold()), None)
    return named or (rows[0] if len(rows) == 1 else None)


def _import_personal(db, manifest, paths, dry_run):
    updates, notes, report = [], {}, []
    library_file = library_path(db)
    seen = set()
    for item in manifest["items"]:
        if not isinstance(item, dict):
            raise ValueError("Invalid personal record")
        edition, digest, k = (item.get(field) for field in ("edition", "digest", "verse"))
        member, stamp = item.get("note"), item.get("bookmarked_at")
        if (
            not isinstance(edition, str) or not re.fullmatch(r"[\w.-]+", edition)
            or not isinstance(digest, str) or not SHA256.fullmatch(digest)
            or type(k) is not int or not 1 <= k // 1000000 <= 66
            or (member is None and stamp is None)
            or (member is not None and (
                not isinstance(member, str) or not re.fullmatch(r"notes/[0-9]+\.txt", member)
                or member not in paths or member in seen
            ))
            or (stamp is not None and (not isinstance(stamp, str) or not STAMP.fullmatch(stamp)))
        ):
            raise ValueError("Invalid personal record")
        content = None
        if member is not None:
            seen.add(member)
            content = paths[member].read_bytes()
            content.decode("utf-8")
        destination = _find_verse(db, edition, digest, k)
        if not destination:
            report.append(f"Skipped {edition} {label(k)}: matching edition or verse unavailable")
            continue
        version, text = destination
        if stamp is not None:
            updates.append((version, k, stamp))
        if content is not None:
            primary = note_file(library_file, version, k)
            original_header = f"{label(k)} [{edition}] {text}".encode("utf-8")
            if edition != version and content.splitlines()[:1] == [original_header]:
                content = f"{label(k)} [{version}] {text}".encode("utf-8") + content[len(original_header):]
            original = primary.read_bytes() if primary.exists() else None
            existing = notes[primary][0] if primary in notes else original
            if existing == content:
                continue
            if existing and has_note(existing, version, k, text):
                checksum = hashlib.sha256(content).hexdigest()
                primary = primary.with_name(primary.stem + f".conflict-{checksum}.txt")
                report.append(f"Conflicting note for {version} {label(k)}; incoming copy: {primary}")
                if primary in notes or (primary.exists() and primary.read_bytes() == content):
                    continue
                original = None
            notes[primary] = (content, original)
    if seen != set(paths):
        raise ValueError("Bundle contains unreferenced personal notes")
    report.append(f"{'Would merge' if dry_run else 'Merged'} {len(updates)} bookmarks and {len(notes)} notes")
    if dry_run:
        return report
    written = []
    try:
        with db:
            for version, k, stamp in updates:
                db.execute(
                    "INSERT INTO bookmarks VALUES(?,?,?) ON CONFLICT(version,k) DO UPDATE "
                    "SET added_at=min(bookmarks.added_at,excluded.added_at)", (version, k, stamp)
                )
            for target, (content, existing) in notes.items():
                target.parent.mkdir(mode=0o700, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=target.parent) as directory:
                    staged = Path(directory) / "note.txt"
                    staged.write_bytes(content)
                    staged.chmod(0o600)
                    if existing is None:
                        os.link(staged, target)
                    else:
                        if target.read_bytes() != existing:
                            raise ValueError(f"Note changed during import: {target}")
                        os.replace(staged, target)
                    written.append((target, existing))
    except BaseException:
        for target, previous in reversed(written):
            if previous is None:
                target.unlink()
            else:
                target.write_bytes(previous)
        raise
    return report


def import_bundle(db, bundle, *, into=None, dry_run=False):
    try:
        with ZipFile(Path(bundle).expanduser()) as archive, tempfile.TemporaryDirectory() as directory:
            manifest = _manifest(archive)
            paths = _stage_members(archive, manifest, Path(directory))
            if manifest["scope"] == "personal":
                if into is not None:
                    raise ValueError("Personal bundles merge into the active library")
                return _import_personal(db, manifest, paths, dry_run)
            with closing(_read_snapshot(paths["library.db"])) as source:
                if manifest["scope"] == "full":
                    return _restore_full(source, paths, into, dry_run)
                if into is not None:
                    raise ValueError("Resource bundles merge into the active library")
                db.execute("SAVEPOINT import_bundle")
                try:
                    kept = _copy_resources(source, db)
                    if dry_run:
                        db.execute("ROLLBACK TO import_bundle")
                except BaseException:
                    db.execute("ROLLBACK TO import_bundle")
                    raise
                finally:
                    db.execute("RELEASE import_bundle")
                return [
                    *[f"Kept existing study resource {name}" for name in kept],
                    "Resource bundle can be imported" if dry_run else "Imported resource bundle",
                ]
    except (BadZipFile, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"Invalid BVim bundle: {error}") from error


def menu(db, action=None):
    """Run the shared setup and reader transfer menu."""
    try:
        if action is None:
            print("\nImport / Export\n\n  i. Import a bundle\n  e. Export a bundle")
            operation = input("\nChoose i or e (Enter to cancel): ").strip().lower()
            action = {"i": "import", "e": "export"}.get(operation)
            if action is None:
                return
        if action == "export":
            print(
                "\nExport bundle\n\n"
                "  1. Full library\n"
                "  2. Personal notes and bookmarks\n"
                "  3. Resources"
            )
            choice = input("\nWhat to export [1-3, Enter to cancel]: ").strip()
            if choice not in ("1", "2", "3"):
                return
            scope = SCOPES[int(choice) - 1]
            identifiers = ()
            if scope == "resources":
                catalogs = _select_resources(db, ())
                print("\nAvailable resources\n")
                for kind, names in zip(("edition", "study", "lexicon"), catalogs):
                    print(" ".join(f"{kind}:{name}" for name in sorted(names)))
                identifiers = input("\nResource IDs separated by commas (Enter for all): ").strip()
                identifiers = [item.strip() for item in identifiers.split(",") if item.strip()]
            path = input("\nBundle filename (Enter for a dated name): ").strip()
            print(export_bundle(db, path, scope, identifiers))
        else:
            path = input("Bundle file to import (Enter to cancel): ").strip()
            if not path:
                return
            with ZipFile(Path(path).expanduser()) as archive:
                scope = _manifest(archive)["scope"]
            target = None
            if scope == "full":
                target = input("New library database path (Enter to cancel): ").strip()
                if not target:
                    return
            print("\n".join(import_bundle(db, path, into=target, dry_run=True)))
            if input("Apply import [y/N]? ").strip().lower() == "y":
                print("\n".join(import_bundle(db, path, into=target)))
                if target:
                    print(f"Open the restored library by setting BVIM_DB to {Path(target).expanduser()}.")
    except (ValueError, OSError, sqlite3.Error, BadZipFile) as error:
        print(f"Bundle error: {error}")
    except (EOFError, KeyboardInterrupt):
        print()
