import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

import bundles
import lexdata
import lexical
import library
import study
from refs import bounds

JOHN = bounds("John 1:1")[0]
FIXTURES = Path(__file__).parent / "fixtures" / "lexical"


class BundleTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.path = self.folder / "source.db"
        self.db = library.connect(self.path)
        self.addCleanup(self.db.close)
        self.text = self.folder / "original.txt"
        self.text.write_bytes(b"Jn 1:1 first second\r\n")
        library.install(self.db, self.text, "A")

    def note(self, path, edition, content):
        note = bundles.note_file(path, edition, JOHN)
        note.parent.mkdir(exist_ok=True)
        note.write_text(content, encoding="utf-8")
        return note

    def ingest(self, db, source):
        lexdata.ingest(
            db, FIXTURES / (source + ".tsv"), source, lexdata.CATALOG[source], lambda _: None
        )

    def resource(self):
        self.ingest(self.db, "macula-greek")
        digest, = self.db.execute("SELECT digest FROM editions WHERE name='A'").fetchone()
        corpus, = self.db.execute("SELECT digest FROM lex_sources WHERE name='macula-greek'").fetchone()
        file = self.folder / "study.jsonl"
        file.write_text(json.dumps({
            "term": "test", "kind": "lexicon", "body": "body",
            "references": [{
                "version": "A", "ref": "Jn 1:1", "position": 1, "surface": "first",
                "edition_digest": digest,
                "tokens": [{"source": "macula-greek", "digest": corpus, "id": "n43001001005"}],
            }],
        }))
        study.load(self.db, file, "study", "example", "example")

    def test_full_restore_preserves_data_and_notes(self):
        self.resource()
        note = self.note(self.path, "A", "John 1:1 [A] first second\n\nMy note\n")
        library.toggle_bookmark(self.db, "A", JOHN)
        bundle = self.folder / "full.zip"
        bundles.export_bundle(self.db, bundle)
        target = self.folder / "restored.db"
        bundles.import_bundle(self.db, bundle, into=target, dry_run=True)
        self.assertFalse(target.exists())
        bundles.import_bundle(self.db, bundle, into=target)
        self.assertEqual(bundles.note_file(target, "A", JOHN).read_bytes(), note.read_bytes())
        with closing(library.connect(target)) as restored:
            self.assertEqual(library.bookmarks(restored), library.bookmarks(self.db))
            self.assertEqual(lexical.verse(restored, JOHN), lexical.verse(self.db, JOHN))
            self.assertEqual(lexical.aligned(restored, "A", JOHN, 1), lexical.aligned(self.db, "A", JOHN, 1))
            self.assertTrue(library.search(restored, ["A"], "first"))
        with self.assertRaisesRegex(ValueError, "already exist"):
            bundles.import_bundle(self.db, bundle, into=target)

    def test_export_adds_zip_suffix_to_supplied_name(self):
        requested = self.folder / "my.backup"
        bundle = self.folder / "my.backup.zip"
        self.assertIn(str(bundle), bundles.export_bundle(self.db, requested))
        with ZipFile(bundle) as archive:
            self.assertIn("manifest.json", archive.namelist())
        with self.assertRaisesRegex(ValueError, "Bundle already exists"):
            bundles.export_bundle(self.db, requested)

    def test_export_cli_generates_a_dated_filename(self):
        command = [sys.executable, str(Path(__file__).resolve().parents[1] / "ui.py")]
        result = subprocess.run(
            [*command, "bundle", "export", "--scope", "personal"],
            cwd=self.folder,
            env=dict(os.environ, BVIM_DB=str(self.path)),
            capture_output=True,
            text=True,
            check=True,
        )
        [bundle] = self.folder.glob("*.zip")
        self.assertRegex(bundle.name, r"^bvim-personal-\d{8}-\d{6}-\d{6}\.zip$")
        self.assertIn(bundle.name, result.stdout)

    def test_personal_merge_matches_renamed_text_and_keeps_conflicting_note(self):
        self.note(self.path, "A", "John 1:1 [A] first second\n\nImported note\n")
        library.toggle_bookmark(self.db, "A", JOHN)
        stamp = library.bookmarks(self.db)[0][2]
        bundle = self.folder / "personal.zip"
        bundles.export_bundle(self.db, bundle, "personal")
        target = self.folder / "other.db"
        with closing(library.connect(target)) as other:
            self.assertIn("Skipped A John 1:1", bundles.import_bundle(other, bundle, dry_run=True)[0])
            library.install(other, self.text, "B")
            original = self.note(target, "B", "local note")
            preview = bundles.import_bundle(other, bundle, dry_run=True)
            self.assertIn("Conflicting note", preview[0])
            self.assertEqual(list(original.parent.iterdir()), [original])
            self.assertFalse(library.bookmarks(other))
            bundles.import_bundle(other, bundle)
            bundles.import_bundle(other, bundle)
            self.assertEqual(library.bookmarks(other), [(JOHN, "B", stamp)])
            self.assertEqual(original.read_text(), "local note")
            conflict, = original.parent.glob("*.conflict-*.txt")
            self.assertEqual(conflict.read_text(), "John 1:1 [B] first second\n\nImported note\n")

    def test_selective_resource_import_includes_dependencies_and_remaps_tokens(self):
        self.resource()
        library.install(self.db, self.text, "UNSELECTED")
        library.toggle_bookmark(self.db, "A", JOHN)
        self.note(self.path, "A", "personal")
        bundle = self.folder / "resources.zip"
        bundles.export_bundle(self.db, bundle, "resources", ["study:study"])
        with ZipFile(bundle) as archive:
            self.assertEqual(set(archive.namelist()), {"manifest.json", "library.db"})
        target = self.folder / "other.db"
        with closing(library.connect(target)) as other:
            self.ingest(other, "macula-hebrew")
            bundles.import_bundle(other, bundle, dry_run=True)
            self.assertEqual(other.execute("SELECT name FROM lex_sources").fetchall(), [("macula-hebrew",)])
            bundles.import_bundle(other, bundle)
            self.assertEqual(other.execute("SELECT name FROM editions").fetchall(), [("A",)])
            self.assertEqual(lexical.aligned(other, "A", JOHN, 1), lexical.aligned(self.db, "A", JOHN, 1))
            self.assertFalse(library.bookmarks(other))
            self.assertFalse(bundles.notes_path(target).exists())

    def test_checksum_failure_leaves_destination_unmodified(self):
        self.note(self.path, "A", "personal")
        bundle = self.folder / "personal.zip"
        bundles.export_bundle(self.db, bundle, "personal")
        damaged = self.folder / "damaged.zip"
        with ZipFile(bundle) as valid, ZipFile(damaged, "w") as invalid:
            invalid.writestr("manifest.json", valid.read("manifest.json"))
            invalid.writestr("notes/0.txt", b"wrong")
        with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
            bundles.import_bundle(self.db, damaged)
