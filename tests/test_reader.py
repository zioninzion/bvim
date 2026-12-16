import curses
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import DEFAULT, patch

import library
import study
from bundles import note_file
from reader import State, interact
from refs import book, bounds, label, note_reference_query, search_ranges

ROOT = Path(__file__).resolve().parents[1]


class Screen:
    def __init__(self, keys, size):
        self.keys = iter(keys)
        self.size = size
        self.output = []
        self.rows = {}
        self.paint = []

    def get_wch(self):
        return next(self.keys)

    def getmaxyx(self):
        return self.size

    def addnstr(self, y, x, line, n, attr):
        self.output.append(line[:n])
        self.rows[y] = (line[:n], attr)
        self.paint.append((y, x, line[:n], attr))

    def erase(self):
        self.rows.clear()

    def refresh(self):
        pass

    def clearok(self, flag):
        pass


class ReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "db"
        self.f = self.path.with_suffix(".txt")
        self.db = library.connect(self.path)
        self.addCleanup(self.db.close)
        self.f.write_bytes(
            "Gen. 1:1  λόγος [אב]  \r\nJohn 3:16 eternal life\nJohn 3:17 life and works\nJohn 4:1 faith works".encode()
        )
        library.install(self.db, self.f, "A")

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / "ui.py"), *args],
            env=dict(os.environ, BVIM_DB=str(self.path)),
            capture_output=True,
            check=False,
        )

    def test_shared_reference_examples(self):
        examples = json.loads((ROOT / "tests/fixtures/reader-passages.json").read_text())
        corpus = sorted({bounds(ref)[0] for _, expected in examples for ref in expected})
        for query, expected in examples:
            matched = [label(k) for lo, hi in search_ranges(query)
                       for k in corpus if lo <= k <= hi]
            self.assertEqual(matched, expected, query)

    def test_atlcs_launch_preserves_edition_and_disjoint_selection(self):
        self.f.write_text("John 3:16 first\nJohn 3:17 middle\nJohn 3:18 last")
        library.install(self.db, self.f, "ASV")
        link = "https://example.test/#bible/asv/42/3/16,18"
        result = self.cli(link)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [b"John 3:16 [ASV] first", b"John 3:18 [ASV] last"])
        self.assertIn(b"Install KJV", self.cli(link.replace("asv", "kjv")).stderr)
        self.assertIn(b"John 3:19 is unavailable", self.cli(link + ",19").stderr)
        import ui
        def terminal(run, state, query):
            run(Screen("yQ", (12, 80)), state, query)
        with patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True), \
             patch("reader.curses.wrapper", side_effect=terminal), patch.object(curses, "curs_set"), \
             patch("reader.copy_to_clipboard") as copy:
            ui.run(self.db, ui.parse_args([link]))
        copy.assert_called_once_with(result.stdout.decode().strip())

    def test_study_brackets_cross_verse_boundaries_and_restore_origin(self):
        fixture = self.path.with_suffix(".jsonl")
        refs = [("a", "Genesis 1:1"), ("b", "John 3:16"), ("c", "John 3:16"), ("d", "John 4:1")]
        fixture.write_text("\n".join(json.dumps({"term": term, "kind": "cross-reference",
            "body": "body", "references": [{"ref": ref, "version": "A"}]}) for term, ref in refs))
        study.load(self.db, fixture, "notes", "fixture", "test")
        for start, motions, verse, term in [
            ("Genesis 1:1", "2]", "John 3:16", "c"),
            ("John 3:16", "2]", "John 4:1", "d"),
            ("John 3:17", "[", "John 3:16", "c"),
            ("John 4:1", "2[", "John 3:16", "b"),
            ("John 3:16", "]][\x0f", "John 4:1", "d"),
            ("John 3:16", "99]", "John 4:1", "d"),
        ]:
            with self.subTest(start=start,motions=motions), patch.object(curses,"curs_set"):
                state = State(self.db, ["A"], start)
                screen = Screen("\n" + motions + "Q", (12, 80))
                interact(screen, state)
                self.assertEqual(label(state.k), verse)
                self.assertTrue(any(f" · {term} " in line and attr & curses.A_REVERSE
                                    for line, attr in screen.rows.values()))

    def test_pronunciation_in_word_inspector(self):
        import pronunciations
        fixture = self.path.with_suffix(".json")
        fixture.write_text(json.dumps([["Abel Beth Maacah", ["A B M", "variant"]],
                                       ["Lot", ["laht"]]]))
        self.assertEqual(self.cli("pronunciations", str(fixture)).returncode, 0)
        for index in range(3):
            self.assertEqual(pronunciations.selected(self.db, "Abel Beth Maacah.", "Genesis 1:1", index),
                             [("Abel Beth Maacah", "A B M / variant")])
        self.assertFalse(pronunciations.selected(self.db, "cast a lot", "Genesis 1:1", 2))
        self.f.write_text("Gen 1:1 Lot heard")
        library.install(self.db, self.f, "P")
        with patch.object(curses, "curs_set"):
            screen = Screen("w\n\nQ", (12, 80))
            interact(screen, State(self.db, ["P"]))
        self.assertIn("Pronunciation · Lot · laht", screen.output)

    def test_display_settings_restore_on_restart_and_named_session(self):
        with patch.object(curses, "curs_set"):
            interact(Screen("#Hz|D:session save Reading\nQ", (12, 80)), State(self.db, ["A"]))
            with patch("reader.verse_lines", wraps=__import__("reader").verse_lines) as render:
                interact(Screen("#:session Reading\nQ", (12, 80)), State(self.db, ["A"]))
            for call in (render.call_args_list[0], render.call_args_list[-1]):
                layout = call.kwargs
                self.assertFalse(layout["numbers"] or layout["headings"])
                self.assertTrue(layout["changes"] and layout["expanded"] and layout["parallel"])

    def test_cycle_translations_at_current_verse(self):
        self.f.write_text("Gen 1:1 only Genesis\n")
        library.install(self.db, self.f, "B")
        self.f.write_text("John 3:16 another translation\n")
        library.install(self.db, self.f, "C")
        state = State(self.db, ["A"], "John 3:16")
        verse = state.k
        screen = Screen("VV\x0fq", (8, 50))
        with patch("reader.curses.curs_set"):
            interact(screen, state)
        self.assertTrue(any("another translation" in line for line in screen.output))
        self.assertEqual([row[:2] for row in state.back], [(("A",), verse)])
        self.assertEqual([row[:2] for row in state.forward], [(("A",), verse)])
        self.assertEqual((state.versions, state.k), (("C",), verse))

    def test_compare_verse_pages_keep_active_translation_and_restore_reader(self):
        for version, ref, text in [
            ("B", "John 3:16", "second edition"),
            ("C", "John 3:16", "current edition"),
            ("D", "Genesis 1:1", "different verse"),
        ]:
            self.f.write_text(f"{ref} {text}\n")
            library.install(self.db, self.f, version)
        state = State(self.db, ["C", "B"], "John 3:16")
        screen = Screen("wwcl\x1b\x0f\tQ", (8, 60))
        with patch.object(curses, "curs_set"):
            interact(screen, state)
        compared = [line for line in screen.output if "│" in line]
        self.assertEqual([re.findall(r"\[(\w+)\]", line) for line in compared],
                         [["C", "B"], ["C", "A"], ["C", "A"]])
        self.assertTrue(screen.rows[7][0].startswith("Word 2: edition"))
        self.assertEqual((state.versions, label(state.k)), (("C", "B"), "John 3:16"))

    def test_compare_narrow_screen_scroll_and_single_translation(self):
        self.f.write_text("John 3:16 " + "long text " * 12 + "ending\n")
        library.install(self.db, self.f, "B")
        state = State(self.db, ["A"], "John 3:16")
        screen = Screen("c" + "j" * 20 + "\x1bjcQ", (5, 24))
        with patch.object(curses, "curs_set"):
            interact(screen, state)
        self.assertIn("[A] eternal life", screen.output)
        self.assertTrue(any(line.startswith("[B] long text") for line in screen.output))
        self.assertTrue(any("ending" in line for line in screen.output))
        self.assertTrue(screen.rows[0][0].startswith("NORMAL  John 3:17"))
        self.assertTrue(screen.rows[4][0].startswith("Only one installed"))

    def test_versions_picker_switches_and_retains_current_verse(self):
        self.f.write_text("John 3:16 another translation\n")
        library.install(self.db, self.f, "B")
        self.f.write_text("Genesis 1:1 only Genesis\n")
        library.install(self.db, self.f, "C")
        state = State(self.db, ["A"], "John 3:16")
        screen = Screen(":versions\nj\n:v\nj\n\x1bq", (8, 50))
        with patch.object(curses, "curs_set"):
            interact(screen, state)
        self.assertIn("A (active)", screen.output)
        self.assertIn("B (active)", screen.output)
        self.assertIn("Reference unavailable in selected editions", screen.output)
        self.assertEqual((state.versions, label(state.k)), (("B",), "John 3:16"))

    def test_long_study_note_scrolls_and_highlights_words(self):
        state = State(self.db, ["A"], "Jn 3:16")
        screen = Screen("\nG2bw\x1bq", (6, 30))
        note = "start " * 40 + "\nsecond finish"
        with patch("reader.study.annotations", return_value=[
            ("term", "resource", "note", note, "", "")
        ]), patch("reader.curses.curs_set"):
            interact(screen, state)
        self.assertTrue(any("second finish" in line for line in screen.output))
        self.assertTrue(any(line == "second" for _, _, line, _ in screen.paint))
        self.assertTrue(any(line == "finish" for _, _, line, _ in screen.paint))

    def test_study_note_brackets_jump_between_entries(self):
        state = State(self.db, ["A"], "Jn 3:16")
        screen = Screen("\n[j]u\x122]]3[[\x1bq", (5, 32))
        entries = [
            (term, "resource", "note", "opening\ncontinuation", "", "")
            for term in ("one", "two", "three", "four")
        ]
        with patch("reader.study.annotations", return_value=entries), patch(
            "reader.curses.curs_set"
        ):
            interact(screen, state)
        selected = [
            line
            for y, _, line, attr in screen.paint
            if 0 < y < 4 and attr & curses.A_REVERSE
            and (line.startswith("note · ") or line == "continuation")
        ]
        self.assertEqual(
            [
                line.split()[2] if line.startswith("note · ") else line
                for line in selected
            ],
            [
                "one", "one", "continuation", "two", "continuation", "two",
                "two", "four", "four", "four", "one", "one",
            ],
        )

    def test_study_enter_skips_self_link_and_opens_other_linked_verses(self):
        fixture = self.path.with_suffix(".jsonl")
        entries = [("first", ["John 3:16"]), ("second", ["John 3:16", "John 3:17"])]
        fixture.write_text("\n".join(json.dumps({
            "term": term, "kind": "cross-reference", "body": term + " note",
            "references": [{"ref": ref, "version": "A"} for ref in refs],
        }) for term, refs in entries))
        study.load(self.db, fixture, "notes", "fixture", "test")
        state = State(self.db, ["A"], "John 3:16")
        state.set_hits(state.find("works"), query="works")
        with patch.object(curses, "curs_set"):
            screen = Screen("\n\nQ", (10, 70))
            interact(screen, state)
            self.assertTrue(screen.rows[0][0].startswith("STUDY"))
            self.assertIn("first note", screen.rows[1][0])
            self.assertEqual(state.result_query, "works")
            self.assertEqual(len(state.back), 1)
            screen = Screen("\n]\nj\nQ", (10, 70))
            interact(screen, state)
            self.assertEqual(label(state.k), "John 3:17")

    def test_search_references_in_current_study_note(self):
        query = note_reference_query("See Jn. 3:16, 17; 4:1 and 1 Cor. 13:1–3.")
        self.assertEqual(search_ranges(query), [
            (43003016, 43003016), (43003017, 43003017),
            (43004001, 43004001), (46013001, 46013003),
        ])
        state = State(self.db, ["A"], "Gen 1:1")
        state.set_hits(state.find("works"), query="works")
        original_hits = state.hits
        original_highlights = state.highlights
        entries = [
            ("one", "resource", "note", "Genesis 1:1", "", ""),
            ("two", "resource", "note", "See John 3:16–17 and Jn. 4:1.", "", ""),
        ]
        with patch("reader.study.annotations", return_value=entries), patch(
            "reader.curses.curs_set"
        ):
            for close in ("/", "\x1b"):
                with self.subTest(close=close):
                    screen = Screen(f"\n]w/j{close}qq", (8, 45))
                    interact(screen, state)
                    headers = [line for y, _, line, _ in screen.paint if y == 0]
                    self.assertTrue(headers[4].startswith("NORMAL · RESULTS"))
                    self.assertTrue(headers[5].startswith("NORMAL · RESULTS"))
                    self.assertTrue(headers[6].startswith("STUDY  Genesis"))
                    self.assertTrue(any(line == "[A] life and works" for line in screen.output))
                    self.assertEqual(screen.output.count("note"), 2)
                    self.assertTrue(
                        any("/ or Esc back to note" in line for line in screen.output)
                    )
                    self.assertIs(state.hits, original_hits)
                    self.assertIs(state.highlights, original_highlights)
                    self.assertEqual(state.result_query, "works")
                    self.assertEqual(label(state.k), "Genesis 1:1")
            interact(Screen("\nG/j\nq", (8, 45)), state)
        self.assertEqual([row[0] for row in state.hits], [43003016, 43003017, 43004001])
        self.assertEqual(state.k, 43003017)

    def test_note_citations_skip_grouped_numbers_in_prose(self):
        query = note_reference_query(
            "John 3:16, 1,000 people were there. See John 3:17, 18."
        )
        self.assertEqual(
            search_ranges(query),
            [(43003016, 43003016), (43003017, 43003017), (43003018, 43003018)],
        )

    def test_jump_history_restores_study_note_and_citation_selection(self):
        state = State(self.db, ["A"], "Gen 1:1")
        entries = [
            ("one", "resource", "note", "Genesis 1:1", "", ""),
            ("two", "resource", "note", "See John 3:16–17.\n" + "wrapped " * 35 + "finish", "", ""),
        ]
        screen = Screen("w\n]Gb/j \n\x0f\x0f\t\tQ", (7, 40))
        with patch("reader.study.annotations", return_value=entries), patch(
            "reader.curses.curs_set"
        ):
            interact(screen, state)
        frames = []
        for row, column, line, attr in screen.paint:
            if row == column == 0:
                frames.append([])
            frames[-1].append((row, column, line, attr))
        self.assertTrue(frames[5][0][2].startswith("STUDY"))
        self.assertTrue(any(line == "finish" for _, _, line, _ in frames[5]))
        self.assertEqual(frames[5], frames[11])
        self.assertTrue(frames[8][0][2].startswith("NORMAL · RESULTS"))
        self.assertEqual(frames[8], frames[10])
        self.assertEqual(frames[8], frames[12])
        self.assertEqual(label(state.k), "John 3:17")

    def test_search_same_chapter_citations_from_romans_study_note(self):
        self.f.write_text(
            "Romans 7:8 sin revived\nRomans 7:11 sin deceived me\n"
            "Romans 7:17 sin dwells in me\nRomans 7:20 sin dwells in me\n"
        )
        library.install(self.db, self.f, "RCV")
        state = State(self.db, ["RCV"], "Romans 7:8")
        note = "This chapter, especially in this verse and in vv. 11, 17, 20."
        screen = Screen("\n/j\nq", (8, 60))
        with patch("reader.study.annotations", return_value=[
            ("sin", "resource", "dictionary", note, "", "")
        ]), patch("reader.curses.curs_set"):
            interact(screen, state)
        self.assertEqual([label(row[0]) for row in state.hits], [
            "Romans 7:11", "Romans 7:17", "Romans 7:20",
        ])
        self.assertEqual(label(state.k), "Romans 7:17")

    def test_note_citations_mix_full_and_same_chapter_references(self):
        note = "See John 3:16, v. 11, and vv. 17–20."
        self.assertEqual(search_ranges(note_reference_query(note)), [bounds("John 3:16")])
        query = note_reference_query(note, bounds("Romans 7:8")[0])
        self.assertEqual(search_ranges(query), [
            bounds("John 3:16"), bounds("Romans 7:11"), bounds("Romans 7:17–20"),
        ])

    def test_refs(self):
        for phrase in ("Jn3:16", "John 3:16", "jhn 3 : 16", "John 3 16"):
            self.assertEqual(bounds(phrase), (43003016, 43003016))
        self.assertEqual(bounds("1Co 14:26-15:1"), (46014026, 46015001))
        self.assertEqual(bounds("gen 3 2"), bounds("Gen 3:2"))
        self.assertEqual(bounds("gen 3 4 6"), bounds("Gen 3:4-6"))
        self.assertEqual(bounds("1 Cor. 14 1 4"), bounds("1Co 14:1-4"))
        self.assertEqual(book("S.S."), 22)
        with self.assertRaisesRegex(ValueError, "Suggestions"):
            bounds("Ju")
        for ref in ("Jn 3:4-1", "Jn 2:x", "1Cor2:1000"):
            with self.assertRaises(ValueError):
                bounds(ref)

    def test_phi_alias(self):
        for alias in ("phi", "PHI", "Phi.", "Phil", "Php"):
            self.assertEqual(book(alias), 50)
            self.assertEqual(bounds(f"{alias} 2"), bounds("Philippians 2"))
            self.assertEqual(bounds(f"{alias} 4:13"), bounds("Philippians 4:13"))
        self.assertEqual(search_ranges("phi 4:13"), [bounds("Philippians 4:13")])
        self.assertEqual(search_ranges(note_reference_query("See Phi. 4:13.")),
                         [bounds("Philippians 4:13")])
        for alias in ("Phm", "Philem", "Philemon"):
            self.assertEqual(book(alias), 57)

    def test_single_chapter_references(self):
        for ref in ("Jud", "Oba", "Phm", "2 Jn", "3 Jn"):
            self.assertEqual(bounds(f"{ref} 3"), bounds(f"{ref} 1:3"))
            self.assertEqual(bounds(f"{ref} 3-5"), bounds(f"{ref} 1:3-5"))
        self.assertEqual(bounds("SOS 2"), bounds("Song of Solomon 2"))
        self.assertEqual(bounds("Jdg 2"), bounds("Judges 2"))
        self.assertEqual(
            self.cli("lex", "Jude", "3").returncode,
            self.cli("lex", "Jude", "1:3").returncode,
        )

    def test_dotted_references(self):
        self.assertEqual(bounds("1 Cor. 14.26-15.1"), bounds("1Co14:26-15:1"))
        self.assertEqual(
            self.cli("John", "3.16").stdout, self.cli("John", "3:16").stdout
        )
        state = State(self.db, ["A"], "John 4:1")
        with patch.object(curses, "curs_set"):
            interact(Screen(":3.16\nq", (12, 40)), state)
        self.assertEqual(label(state.k), "John 3:16")

    def test_centered_reader(self):
        for height, width in ((5, 12), (8, 40), (25, 80)):
            for ref in ("Gen. 1:1", "Jn 3:16", "Jn 3:17", "Jn 4:1"):
                state = State(self.db, ["A"], ref)
                screen = Screen("q", (height, width))
                with patch.object(curses, "curs_set"):
                    interact(screen, state)
                line, attr = screen.rows[height // 2]
                self.assertTrue(line.startswith(str(state.k % 1000) + " "))
                self.assertEqual(attr, curses.A_REVERSE)
                if width >= 40 and ref == "Jn 3:17":
                    self.assertIn("eternal life", screen.rows[height // 2 - 1][0])
                    self.assertEqual(
                        screen.rows[height // 2 + 1],
                        ("John · Chapter 4", curses.A_BOLD),
                    )

    def test_undo_and_redo_reader_navigation(self):
        cases = [
            ("2juq", "Gen 1:1"),
            ("2ju\x12q", "John 3:17"),
            ("jj2u2\x12q", "John 3:17"),
            ("2juk\x12q", "John 3:17"),
            ("2juj\x12q", "John 3:16"),
            ("j:John 4:1\nuq", "John 3:16"),
            ("/faith\n\nu\x12q", "John 4:1"),
            ("j2u:Rev 1:1\n\x1b\x12q", "John 3:16"),
        ]
        for keys, expected in cases:
            with self.subTest(keys=keys), patch.object(curses, "curs_set"):
                state = State(self.db, ["A"], "Gen 1:1")
                interact(Screen(keys, (24, 80)), state)
                self.assertEqual(state.k, bounds(expected)[0])

    def test_search_result_navigation_shortcuts(self):
        query = "ref: Gen 1:1; John 3:16-17; John 4:1"
        for keys, expected in (
            ("Ggg", "Genesis 1:1"),
            ("2ju\x12", "John 3:17"),
            ("\x06", "John 3:17"),
            ("G\x02", "John 3:16"),
            ("\x04", "John 3:16"),
        ):
            with self.subTest(keys=keys), patch.object(curses, "curs_set"):
                state = State(self.db, ["A"])
                interact(Screen(keys + "\nq", (4, 90)), state, query)
                self.assertEqual(label(state.k), expected)

    def test_relative_numbers_in_search_preview_and_results(self):
        query = "ref: Gen 1:1; John 3:16-17; John 4:1"
        screen = Screen("/" + query + "\x06\nj\nq", (12, 80))
        with patch.object(curses, "curs_set"):
            interact(screen, State(self.db, ["A"]))

        cases = (("SEARCH", [1, 2, 1, 2]), ("NORMAL · RESULTS", [2, 1, 3, 1]))
        refs = ("Genesis 1:1", "John 3:16", "John 3:17", "John 4:1")
        for mode, numbers in cases:
            with self.subTest(mode=mode):
                frame = max(
                    i for i, line in enumerate(screen.output) if line.startswith(mode)
                )
                self.assertEqual(
                    [line.split(" [A]")[0].lstrip() for line in screen.output[frame + 1 : frame + 5]],
                    [f"{number} {ref}" for number, ref in zip(numbers, refs)],
                )

    def test_copy_disjoint_search_results_in_list_order(self):
        state = State(self.db, ["A"], "John 3:17")
        screen = Screen(
            "/ref: John 4:1; John 3:16-17; Gen 1:1\nG ggvj y\x1b\x1bq",
            (12, 100),
        )
        with (
            patch.object(curses, "curs_set"),
            patch("shutil.which", return_value="/test/pbcopy"),
            patch("subprocess.run") as run,
        ):
            interact(screen, state)
        run.assert_called_once_with(
            ["pbcopy"],
            input=(
                "John 4:1 [A] faith works\n"
                "John 3:16 [A] eternal life\n"
                "Genesis 1:1 [A]  λόγος [אב]  "
            ).encode("utf-8"),
            check=True,
        )
        self.assertEqual(state.k, bounds("John 3:17")[0])
        self.assertTrue(any("Copied 3 results" in line for line in screen.output))
        self.assertTrue(
            any(
                line.startswith("* ") and "John 3:16 [A]" in line
                and not attr & curses.A_UNDERLINE
                for _, _, line, attr in screen.paint
            )
        )

    def test_escape_clears_result_selection_and_y_copies_focused_result(self):
        state = State(self.db, ["A"], "Gen 1:1")
        screen = Screen("vj\x1by\x1b\x1bq", (12, 100))
        with patch.object(curses, "curs_set"), patch("reader.copy_to_clipboard") as copy:
            interact(screen, state, "works")
        copy.assert_called_once_with("John 4:1 [A] faith works")

    def test_edit_selected_verses_in_vim(self):
        def edit_file(args, *, check):
            self.assertTrue(check)
            path = Path(args[1])
            self.assertEqual(args[0], "/tmp/test-vim")
            self.assertEqual(path.parent, self.path.parent.resolve() / "edits")
            text = path.read_text()
            path.write_text(text + "Edited\n")

        state = State(self.db, ["A"], "John 3:16")
        screen = Screen("evjeq", (20, 100))
        with (
            patch("shutil.which", return_value="/tmp/test-vim"),
            patch("subprocess.run", side_effect=edit_file),
            patch.object(curses, "def_prog_mode"),
            patch.object(curses, "endwin"),
            patch.object(curses, "reset_prog_mode") as resume,
            patch.object(screen, "clearok", create=True),
        ):
            interact(screen, state)
        files = {
            path.read_text() for path in (self.path.parent / "edits").glob("*.txt")
        }
        self.assertEqual(
            files,
            {
                "John 3:16 [A] eternal life\nEdited\n",
                "John 3:16 [A] eternal life\nJohn 3:17 [A] life and works\nEdited\n",
            },
        )
        self.assertEqual(resume.call_count, 2)
        self.assertEqual(state.anchor, state.resolve("John 3:16"))
        self.assertEqual(label(state.k), "John 3:17")
        self.assertEqual(state.rows(("A",), state.k)[0][1], "life and works")

    def test_theme_selection_and_persistence(self):
        state = State(self.db, ["A"], "John 3:16")
        with patch.object(curses, "has_colors", return_value=False):
            screen = Screen(":th\nj\x1b:theme\nj\nq", (24, 100))
            interact(screen, state)
            self.assertTrue(
                any(
                    "high-contrast · Light text on black (active)" in line
                    for line in screen.output
                )
            )
            self.assertEqual(
                self.db.execute(
                    "SELECT value FROM settings WHERE key='theme'"
                ).fetchone(),
                ("light",),
            )
            screen = Screen(":theme\n\x1bq", (24, 100))
            interact(screen, State(self.db, ["A"], "John 3:16"))
            self.assertTrue(
                any(
                    "light · Dark text on white (active)" in line
                    for line in screen.output
                )
            )
            screen = Screen(":theme\nG\nq", (24, 100))
            interact(screen, state)
            self.assertEqual(
                self.db.execute(
                    "SELECT value FROM settings WHERE key='theme'"
                ).fetchone(),
                ("colorful",),
            )
        self.assertEqual(label(state.k), "John 3:16")

    def test_help_sections_and_section_navigation(self):
        state = State(self.db, ["A"], "John 3:16")
        for size in ((12, 36), (24, 90)):
            screen = Screen("?]]][][]\x1bq", size)
            with patch.object(curses, "curs_set"):
                interact(screen, state)
            headings = [
                row
                for y, _, row, attr in screen.paint
                if y == 1
                and attr & curses.A_BOLD
                and row in (
                    "Normal shortcuts", "Prompt controls", "Colon commands", "Common workflows"
                )
            ]
            self.assertEqual(
                headings,
                [
                    "Normal shortcuts",
                    "Prompt controls",
                    "Colon commands",
                    "Common workflows",
                    "Colon commands",
                    "Common workflows",
                    "Colon commands",
                    "Common workflows",
                ],
            )
            self.assertTrue(any(":scope, :sc" in line for line in screen.output))
            self.assertTrue(any("Find an exact phrase" in line for line in screen.output))
        self.assertEqual(label(state.k), "John 3:16")

    def test_verse_number_gutter(self):
        from reader import verse_lines

        self.f.write_text(
            "John 1:9 alpha beta gamma\nJohn 1:10 alpha beta gamma\nJohn 1:100 alpha beta gamma"
        )
        library.install(self.db, self.f, "Gutter")
        state = State(self.db, ["Gutter"])
        for i, number in enumerate((9, 10, 100)):
            lines, _ = verse_lines(state, i, 16, True, False, False, False, False)
            self.assertEqual(lines, [f"{number:<3} alpha beta", "    gamma"])
        lines, _ = verse_lines(state, 0, 16, False, False, False, False, False)
        self.assertEqual(lines, ["alpha beta", "gamma"])

    def test_book_heading_and_toggle(self):
        state = State(self.db, ["A"], "John 3:16")
        for keys, shown in [("q", True), ("Hq", False)]:
            screen = Screen(keys, (13, 40))
            with patch.object(curses, "curs_set"):
                interact(screen, state)
            self.assertEqual(screen.rows.get(4) == ("JOHN", curses.A_BOLD), shown)
            self.assertEqual(screen.rows.get(5) == ("Chapter 3", curses.A_BOLD), shown)
            self.assertTrue(screen.rows[6][0].startswith("16 "))

    def test_atomic_replace(self):
        for bad in ("Gen 1:1 ok\nGn 1:1 duplicate", "wrong", "Jn 1:1  "):
            self.f.write_text(bad)
            with self.assertRaises(ValueError):
                library.install(self.db, self.f, "a", replace=True)
            self.assertEqual(len(library.search(self.db, ["A"], "life")), 2)
        self.f.write_text("Gen 1:3 replacement")
        _, warnings = library.install(self.db, self.f, "a", replace=True)
        self.assertTrue(warnings)
        self.assertFalse(library.search(self.db, ["A"], "life"))

    def test_cli_compare(self):
        self.assertEqual(self.cli("export", "A").stdout, self.f.read_bytes())
        self.f.write_text("John 3:16 Other\nJohn 3:18 extra")
        library.install(self.db, self.f, "B")
        self.assertEqual(self.cli("use", "B").returncode, 0)
        self.assertEqual(library.edition(self.db), "B")
        rows = [
            json.loads(l)
            for l in self.cli(
                "compare", "Jn3", "-V", "A,B", "--format", "jsonl"
            ).stdout.splitlines()
        ]
        self.assertEqual(
            [r["text"] for r in rows][-4:], ["life and works", None, None, "extra"]
        )
        self.assertEqual(self.cli("read", "John 8").returncode, 2)
        self.assertEqual(self.cli("search", "absent").returncode, 1)

    def test_index(self):
        for q, n in [
            ('"eternal life"', 1),
            ("life NOT eternal", 1),
            ("faith AND works", 1),
            ("life OR faith", 3),
            ("NEAR(life works, 2)", 1),
            ("wor*", 2),
        ]:
            self.assertEqual(len(library.search(self.db, ["A"], q, "Jn3;Jn4")), n)
        self.assertFalse(library.search(self.db, ["A"], "life", "OT"))
        with self.assertRaises(ValueError):
            library.search(self.db, ["A"], '"')

    def test_partial_search_preserves_spaces_and_exact_term_priority(self):
        self.f.write_text(
            "John 1:1 father\nJohn 1:2 a ter and terminal\n"
            "John 1:3 ter\nJohn 1:4 a ter\nJohn 1:5 someone terminal"
        )
        library.install(self.db, self.f, "Partial")

        def records(query):
            return library.search(self.db, ["Partial"], query, highlight=True)

        self.assertEqual([k % 1000 for k, _, _ in records("ter")], [3, 2, 4, 5, 1])
        self.assertEqual([k % 1000 for k, _, _ in records(" ter")], [2, 4, 5])
        self.assertEqual([k % 1000 for k, _, _ in records('" ter"')], [2, 4, 5])
        self.assertEqual([k % 1000 for k, _, _ in records("ter ")], [2])
        father = records("ter")[-1][2]
        self.assertEqual([father[start:end] for start, end in father.spans], ["ther"])
        self.assertEqual(library.search_counts(self.db, ["Partial"], "ter"), (6, 5))
        self.assertEqual(library.search_counts(self.db, ["Partial"], " ter"), (4, 3))
        self.assertIn(
            b"4 hits in 3 verses",
            self.cli("search", " ter", "-V", "Partial", "--count").stdout,
        )
        self.assertEqual(
            [
                k % 1000
                for k, _, _ in library.search(self.db, ["Partial"], " te", "John 1:4")
            ],
            [4],
        )

    def test_command_prompt_word_and_line_editing(self):
        state = State(self.db, ["A"])
        screen = Screen(":wrong command\x15Joh\twrong  \x173.16\nq", (15, 60))
        with patch.object(curses, "curs_set"):
            interact(screen, state)
        self.assertEqual(label(state.k), "John 3:16")

    def test_biblehub_commands(self):
        self.f.write_text("Gen 1:1 first\nS.S. 2:3 second\n1 Cor 14:26 third")
        library.install(self.db, self.f, "Links")
        state = State(self.db, ["Links"])
        with (
            patch.object(curses, "curs_set"),
            patch("webbrowser.open_new_tab") as browser,
        ):
            keys = "xp:le\t\n:par\nj:lexicon\nj:parallel\nq"
            interact(Screen(keys, (16, 60)), state)
        self.assertEqual(
            [c.args[0] for c in browser.call_args_list],
            [
                "https://biblehub.com/text/genesis/1-1.htm",
                "https://biblehub.com/parallel/genesis/1-1.htm",
                "https://biblehub.com/text/songs/2-3.htm",
                "https://biblehub.com/parallel/1_corinthians/14-26.htm",
            ],
        )

    def test_show_opens_current_verse_and_copies_reference(self):
        self.f.write_text("1 Cor 14:26 verse text\n", encoding="utf-8")
        library.install(self.db, self.f, "Links")
        state = State(self.db, ["Links"], "1 Cor 14:26")
        with (
            patch.object(curses, "curs_set"),
            patch("webbrowser.open_new_tab", return_value=True) as browser,
            patch("reader.copy_to_clipboard") as clipboard,
        ):
            interact(Screen(":sho\t\nq", (16, 60)), state)
        browser.assert_called_once_with(
            "https://acswebapps.com/apps/show-words/#ref=1+Corinthians+14%3A26"
        )
        clipboard.assert_called_once_with("1 Corinthians 14:26")
        self.assertEqual(label(state.k), "1 Corinthians 14:26")

    def test_rec_prefers_holy_bible_and_jumps_within_chapter(self):
        state = State(self.db, ["A"], "John 3:16")
        with (
            patch.object(curses, "curs_set"),
            patch("sys.platform", "darwin"),
            patch("subprocess.run") as launch,
            patch("webbrowser.open_new_tab") as browser,
        ):
            interact(Screen(":re\nj:rec\nq", (16, 60)), state)
        self.assertEqual(
            [call.args[0] for call in launch.call_args_list],
            [
                ["open", "-a", "Holy Bible", "https://text.recoveryversion.bible/43_John_3.htm#Joh3-16"],
                ["open", "-a", "Holy Bible", "https://text.recoveryversion.bible/55_2Timothy_3.htm#STi3-16"],
                ["open", "-a", "Holy Bible", "https://text.recoveryversion.bible/43_John_3.htm#Joh3-17"],
            ],
        )
        browser.assert_not_called()

    def test_rec_falls_back_to_verse_requester(self):
        for platform in ("darwin", "linux"):
            with (
                self.subTest(platform=platform),
                patch.object(curses, "curs_set"),
                patch("sys.platform", platform),
                patch(
                    "subprocess.run", side_effect=subprocess.CalledProcessError(1, "open")
                ) as launch,
                patch("webbrowser.open_new_tab", return_value=True) as browser,
            ):
                state = State(self.db, ["A"], "Genesis 1:1")
                interact(Screen(":rec\nq", (16, 60)), state)
                browser.assert_called_once_with(
                    "https://text.recoveryversion.bible/list/?Genesis%201%3A1"
                )
                self.assertEqual(launch.call_count, int(platform == "darwin"))

    def test_personal_notes_filter_preview_and_jump(self):
        for reference, content in (
            ("Genesis 1:1", "Life in context outside the scope"),
            ("John 3:16", "John 3:16 [A] eternal life\n\nLook at life in\ncontext here"),
            ("John 3:17", "John 3:17 [A] life and works\n\n"),
        ):
            path = note_file(self.path, "A", bounds(reference)[0])
            path.parent.mkdir(exist_ok=True)
            path.write_text(content, encoding="utf-8")
        state = State(self.db, ["A"], "Genesis 1:1")
        screen = Screen(":notes John\n/LIFE IN CONTEXT\n\nq", (12, 70))
        with patch.object(curses, "curs_set"):
            interact(screen, state)
        self.assertIn("context here", screen.output)
        self.assertFalse(any("outside the scope" in line for line in screen.output))
        self.assertFalse(any("John 3:17 [A]" in line for line in screen.output))
        self.assertEqual(label(state.k), "John 3:16")

    def test_personal_note_save_feedback_and_exact_command_after_browsing(self):
        state = State(self.db, ["A"], "John 3:16")
        path = note_file(self.path, "A", state.k)
        saved = []

        def vim(args, *, check):
            self.assertEqual(args[:2], ["/usr/bin/vim", "+"])
            self.assertEqual(Path(args[2]).resolve(), path.resolve())
            self.assertEqual(path.read_text(encoding="utf-8"), "John 3:16 [A] eternal life\n\n")
            if saved:
                with path.open("a", encoding="utf-8") as file:
                    file.write("A saved note\n")
            saved.append(path)

        screen = Screen(" :notes\n\x1b:note\n:notes\nQ", (12, 76))
        with (
            patch("shutil.which", return_value="/usr/bin/vim"),
            patch("subprocess.run", side_effect=vim),
            patch.multiple(
                curses, curs_set=DEFAULT, def_prog_mode=DEFAULT,
                endwin=DEFAULT, reset_prog_mode=DEFAULT,
            ),
        ):
            interact(screen, state)
        self.assertEqual(saved, [path, path])
        self.assertTrue(any("No note text saved" in line for line in screen.output))
        self.assertTrue(any("Personal note saved" in line for line in screen.output))
        self.assertIn("A saved note", screen.output)

    def test_verse_list_from_visual_and_marked_search_exports_in_chosen_order(self):
        state = State(self.db, ["A"], "John 3:16")
        export = Path(self.tmp.name) / "Life in John.md"
        screen = Screen(
            "vj:list add Life in John\n\x1b"
            ":sort reference\n/works\nj :list add Life in John\n"
            ":list\n\nJ\x1b"
            f":list export Life in John > {export}\n"
            ":list Life in John\n\nq",
            (12, 76),
        )
        with patch.object(curses, "curs_set"):
            interact(screen, state)
        self.assertEqual(export.read_text(encoding="utf-8"), (
            "# Life in John\n\n"
            "**John 3:17 [A]** life and works\n\n"
            "**John 3:16 [A]** eternal life\n\n"
            "**John 4:1 [A]** faith works\n"
        ))
        self.assertEqual(label(state.k), "John 3:17")

    def test_named_session_reopens_editions_verse_scope_and_query(self):
        self.f.write_text("John 3:17 other life\n", encoding="utf-8")
        library.install(self.db, self.f, "B")
        state = State(self.db, ["A", "B"], "John 3:17")
        with patch.object(curses, "curs_set"):
            interact(Screen(":scope John\n:sort reference\n/life\n:session save Life in John\nQ", (12, 76)), state)
        with closing(library.connect(self.path)) as db:
            resumed = State(db, ["A"], "Genesis 1:1")
            screen = Screen(":session\n\nRQ", (12, 76))
            with patch.object(curses, "curs_set"):
                interact(screen, resumed)
            self.assertEqual((resumed.versions, label(resumed.k)), (("A", "B"), "John 3:17"))
            self.assertEqual((resumed.scope, resumed.sort, resumed.result_query), ("John", "reference", "life"))
            self.assertEqual(resumed.hits[resumed.hit][0], resumed.k)
            self.assertTrue(screen.rows[0][0].startswith("NORMAL · RESULTS"))

    def test_search_history(self):
        with patch.object(curses, "curs_set"):
            state = State(self.db, ["A"])
            interact(Screen("/life\n\n//\x15works\n\nq", (20, 80)), state)
            state = State(self.db, ["A"])
            keys = [
                "/",
                "KEY_UP",
                "KEY_DOWN",
                "\x15",
                *"draft",
                "\x1b",
                "/",
                "\x10",
                "KEY_DOWN",
                "\x1b",
                "q",
            ]
            screen = Screen(keys, (20, 80))
            interact(screen, state)
        prompts = [line.strip() for line in screen.output if line.startswith("/")]
        self.assertEqual(prompts[:3], ["/", "/works", "/"])
        self.assertEqual(prompts[-4:], ["/draft", "/", "/works", "/"])
        self.assertEqual(state.search_history(), ["works", "life"])

    def test_command_history_persists_and_restores_draft(self):
        with patch.object(curses, "curs_set"):
            state = State(self.db, ["A"])
            keys = ":scope John\n:sort reference\n:scope John\n:lookup discarded\x1bq"
            interact(Screen(keys, (20, 90)), state)
            db = library.connect(self.path)
            self.addCleanup(db.close)
            state = State(db, ["A"])
            keys = [
                *":draft",
                "KEY_UP",
                "\x10",
                "KEY_DOWN",
                "\x0e",
                "\x1b",
                ":",
                "KEY_UP",
                "\n",
                "q",
            ]
            screen = Screen(keys, (20, 90))
            interact(screen, state)
        prompts = [
            line.split("  ", 1)[0] for line in screen.output if line.startswith(":")
        ]
        self.assertIn(
            [":draft", ":scope John", ":sort reference", ":scope John", ":draft"],
            [prompts[i : i + 5] for i in range(len(prompts) - 4)],
        )
        self.assertEqual(state.scope, "John")
        self.assertEqual(
            state.prompt_history("command_history"), ["scope John", "sort reference"]
        )
        self.assertEqual(state.search_history(), [])

    def test_command_completion_shows_faint_suffix_and_prefers_recent_command(self):
        state = State(self.db, ["A"])
        screen = Screen(":h\n\x1b:hi\n\x1b:h\nQ", (18, 68))
        with patch.object(curses, "curs_set"):
            interact(screen, state)
        ghost = [(x, line) for _, x, line, attr in screen.paint if attr & curses.A_DIM]
        self.assertIn((3, "story"), ghost)
        self.assertIn((2, "elp"), ghost)
        self.assertIn((2, "istory"), ghost)
        self.assertEqual(state.prompt_history("command_history"), ["history", "help"])
        self.assertTrue(screen.rows[0][0].startswith("HISTORY"))

    def test_tab_cycles_inline_command_matches_without_replacing_prefix(self):
        state = State(self.db, ["A"])
        screen = Screen(":h\t\n\x1b:h\t\nQ", (18, 68))
        with patch.object(curses, "curs_set"):
            interact(screen, state)
        ghost = [(x, line) for _, x, line, attr in screen.paint if attr & curses.A_DIM]
        self.assertEqual(ghost, [(2, "elp"), (2, "istory"), (2, "istory"), (2, "elp")])
        self.assertEqual(state.prompt_history("command_history"), ["help", "history"])
        self.assertTrue(screen.rows[0][0].startswith("HELP"))

    def test_help_command_and_question_mark_open_the_same_panel(self):
        for keys in ("?", ":help\n"):
            state = State(self.db, ["A"])
            screen = Screen(keys + "Q", (18, 68))
            with patch.object(curses, "curs_set"):
                interact(screen, state)
            if keys == "?":
                expected = screen.rows
            else:
                self.assertEqual(screen.rows, expected)

    def test_navigation_timestamps_persist_and_legacy_entries_remain_visible(self):
        initial = State(self.db, ["A"], "Gen 1:1")
        with self.db:
            self.db.execute(
                "INSERT INTO settings VALUES('history', ?)",
                (json.dumps([[["A"], bounds("Gen 1:1")[0]]]),),
            )
        initial.load_navigation()
        initial.jump(["A"], bounds("John 3:16")[0])
        stamp = initial.visited_at
        with self.db:
            initial.save_navigation()
        reopened = State(self.db, ["A"], "John 3:16")
        reopened.load_navigation()
        self.assertEqual(reopened.visited_at, stamp)
        self.assertIsNone(reopened.back[0][2])
        output = self.cli("history").stdout.decode()
        self.assertIn("Genesis 1:1\tA\ttime unavailable", output)
        self.assertIn(f"John 3:16\tA\t{stamp[:19].replace('T', ' ')} UTC", output)

    def test_history_aliases_list_jumps_and_return_to_selection(self):
        for alias in ("his", "hist", "history"):
            with self.subTest(alias=alias), patch.object(curses, "curs_set"):
                state = State(self.db, ["A"], "Gen 1:1")
                screen = Screen(
                    f":John 3:16\n:John 4:1\n\x0f:{alias}\nj\nQ", (12, 68)
                )
                interact(screen, state)
                for prefix in ("John 4:1 [A]", "John 3:16 [A] (current)"):
                    self.assertTrue(any(
                        line.startswith(prefix) and line.endswith(" UTC")
                        for line in screen.output
                    ))
                self.assertEqual(label(state.k), "Genesis 1:1")

    def test_uppercase_q_quits_from_reader_panels(self):
        for keys in ("Q", "?Q", "vQ", "MQ", ":versions\nQ", ":his\nQ"):
            with self.subTest(keys=keys), patch.object(curses, "curs_set"):
                state = State(self.db, ["A"], "John 3:16")
                interact(Screen(keys, (12, 68)), state)

    def test_uppercase_q_is_entered_in_reader_prompts(self):
        for prompt in (":", "/"):
            with self.subTest(prompt=prompt), patch.object(curses, "curs_set"):
                state = State(self.db, ["A"], "John 3:16")
                screen = Screen(prompt + "Q\x1bQ", (12, 68))
                interact(screen, state)
                self.assertTrue(any(line.startswith(prompt + "Q") for line in screen.output))

    def test_navigation_history_survives_reader_restart(self):
        from reader import open_reader

        def session(keys, ref, start, end):
            db = library.connect(self.path)
            try:

                def terminal(run, state, query):
                    self.assertEqual(label(state.k), start)
                    run(Screen(keys, (24, 90)), state, query)
                    self.assertEqual(label(state.k), end)

                with patch("reader.curses.wrapper", side_effect=terminal):
                    open_reader(db, ["A"], ref)
            finally:
                db.close()

        session("j:John 4:1\n\x0fq", "Gen 1:1", "Genesis 1:1", "John 3:16")
        session("\tuq", "", "John 3:16", "John 3:16")
        session("\x12q", "", "John 3:16", "John 4:1")
        session("\x0fq", "", "John 4:1", "John 3:16")
        session("uq", "Gen 1:1", "Genesis 1:1", "John 3:16")

    def test_search_submission_and_result_jump(self):
        for ending, expected in [("j\x1b\x1bq", "Genesis 1:1"), ("j\nq", "John 3:17")]:
            state = State(self.db, ["A"], "Gen1:1")
            with patch.object(curses, "curs_set"):
                interact(Screen("/\x15life\n" + ending, (18, 80)), state)
            self.assertEqual(label(state.k), expected)
            self.assertEqual(len(state.verse_jumps(state.back)), int(expected != "Genesis 1:1"))

    def test_search_results_keys_return_to_editable_query(self):
        cases = (
            ("/life\njq", ""),
            ("/", "life"),
            ("/life\n\n//\x15discarded\x1bR\x1b", ""),
        )
        for keys, initial_query in cases:
            with self.subTest(keys=keys), patch.object(curses, "curs_set"):
                state = State(self.db, ["A"], "Gen 1:1")
                screen = Screen(keys + "\x15works\n\nq", (18, 80))
                interact(screen, state, initial_query)
                first_results = next(
                    i
                    for i, line in enumerate(screen.output)
                    if line.startswith("NORMAL · RESULTS")
                )
                prompts = [
                    line.strip()
                    for line in screen.output[first_results + 1 :]
                    if line.startswith("/")
                ]
                self.assertIn(("/life", "/"), zip(prompts, prompts[1:]))
                self.assertIn("/works", prompts)
                self.assertEqual(label(state.k), "John 3:17")

    def test_slash_on_opened_search_hit_returns_to_focused_result(self):
        state = State(self.db, ["A"], "Gen 1:1")
        screen = Screen("/life\nj\n/\n//\x1bq", (18, 80))
        with patch.object(curses, "curs_set"):
            interact(screen, state)
        results = [
            line for line in screen.output if line.startswith("NORMAL · RESULTS")
        ]
        self.assertEqual(len(results), 4)
        self.assertTrue(all("John 3:17" in line for line in results[-2:]))
        self.assertEqual(label(state.k), "John 3:17")
        self.assertTrue(any(line.startswith("/life") for line in screen.output))

    def test_reference_search(self):
        query = "John 3.17,16-17; Gen 1:1; John 4"
        rows = library.search(self.db, ["A"], query)
        self.assertEqual(
            [label(k) for k, _, _ in rows],
            ["John 3:17", "John 3:16", "Genesis 1:1", "John 4:1"],
        )
        self.assertEqual(library.search_counts(self.db, ["A"], query, "NT"), (3, 3))
        self.assertEqual(
            self.cli("search", query, "--limit", "1").stdout.decode().split(" [")[0],
            "John 3:17",
        )
        state = State(self.db, ["A"])
        with patch.object(curses, "curs_set"):
            interact(Screen("/" + query + "\nj\nq", (18, 80)), state)
        self.assertEqual(label(state.k), "John 3:16")
        with self.assertRaises(ValueError):
            library.search(self.db, ["A"], "John 3:16; unknown")
        self.assertEqual(len(library.search(self.db, ["A"], "ref: John")), 3)

    def test_bare_terminal_launch(self):
        import ui

        self.f.write_text(
            "Mat 3:5 first\nMat 3:6 second\nMat 3:7 third\n1 Cor 14:26 first"
        )
        library.install(self.db, self.f, "Launch")
        for args, mode, focus, anchor, hits in [
            (["mat", "3:5"], "NORMAL", "Matthew 3:5", None, 0),
            (["mat", "3", "5", "7"], "VISUAL", "Matthew 3:5", 2, 0),
            (["mat", "3:5-7"], "VISUAL", "Matthew 3:5", 2, 0),
            (
                ["mat", "3:5", "1", "Cor", "14:26"],
                "NORMAL · RESULTS",
                "Matthew 3:5",
                None,
                2,
            ),
            (["first"], "NORMAL · RESULTS", "Matthew 3:5", None, 2),
            (["unknown word"], "SEARCH", "Matthew 3:5", None, 0),
        ]:
            screen = Screen("\x1b\x1bq" if mode.endswith("RESULTS") else "\x1bq", (20, 80))

            def drive(
                app, state, query, anchor=anchor, screen=screen, focus=focus, hits=hits
            ):
                self.assertEqual(state.anchor, anchor)
                app(screen, state, query)
                self.assertEqual(label(state.k), focus)
                self.assertEqual(len(state.hits), hits)

            with (
                patch.dict(os.environ, BVIM_DB=str(self.path)),
                patch.object(sys.stdin, "isatty", return_value=True),
                patch.object(sys.stdout, "isatty", return_value=True),
                patch.object(curses, "wrapper", side_effect=drive),
            ):
                self.assertEqual(ui.main([*args, "-V", "Launch"]), 0)
            self.assertTrue(screen.output[0].startswith(mode), screen.output[0])

    def test_modal(self):
        for size in ((5, 18), (24, 80)):
            state = State(self.db, ["A"])
            screen = Screen("2jmGM\n:Jn4\n\x0f\t/\x15absent\x1bgg/\x15life\n\nNq", size)
            with patch.object(curses, "curs_set"):
                interact(screen, state)
            self.assertEqual(label(state.k), "John 3:17")
            self.assertEqual(
                self.db.execute("SELECT k FROM bookmarks").fetchone()[0], 43003017
            )
            self.assertEqual(state.back[-1][1], 43003016)
            self.db.execute("DELETE FROM bookmarks")
            self.db.commit()

    def test_bookmarks_persist_in_creation_order_and_can_be_removed(self):
        state = State(self.db, ["A"], "John 3:17")
        with patch.object(curses, "curs_set"):
            interact(Screen("mkmq", (8, 60)), state)
        with closing(library.connect(self.path)) as reopened:
            state = State(reopened, ["A"], "Gen 1:1")
            screen = Screen("Mj\nmq", (8, 60))
            with patch.object(curses, "curs_set"):
                interact(screen, state)
            self.assertEqual(label(state.k), "John 3:16")
            bookmarks = library.bookmarks(reopened)
            self.assertEqual([label(k) for k, _, _ in bookmarks], ["John 3:17"])
        rows = [line for line in screen.output if line.endswith(" UTC")]
        self.assertTrue(rows[0].startswith("John 3:17"))
        self.assertTrue(rows[1].startswith("John 3:16"))

    def test_opened_bookmarks_cycle_and_wrap_in_timestamp_order(self):
        state = State(self.db, ["A"], "John 3:17")
        screen = Screen("mkmM\nNn2nmNq", (8, 60))
        with patch.object(curses, "curs_set"):
            interact(screen, state)
        visited = [line for line in screen.output if re.fullmatch(r"Bookmark \d/\d", line)]
        self.assertEqual(visited, ["Bookmark 2/2", "Bookmark 1/2", "Bookmark 1/2", "Bookmark 1/1"])
        self.assertEqual(label(state.k), "John 3:16")

    def test_bookmark_underlines_only_the_verse_number(self):
        state = State(self.db, ["A"], "John 3:16")
        screen = Screen("m#m#q", (8, 60))
        with patch.object(curses, "curs_set"):
            interact(screen, state)
        underlined = [line for _, _, line, attr in screen.paint if attr & curses.A_UNDERLINE]
        self.assertEqual(underlined, ["16"])

    def test_space_reopens_saved_verse_note(self):
        state = State(self.db, ["A"], "John 3:16")
        paths = []

        def vim(argv, *, check):
            note = Path(argv[-1])
            paths.append(note)
            verse = "John 3:16 [A] eternal life\n\n"
            if len(paths) == 1:
                self.assertEqual(note.read_text(), verse)
                note.write_text(verse + "My note\n")
            else:
                self.assertEqual(note.read_text(), verse + "My note\n")

        screen = Screen("  q", (8, 60))
        with (
            patch("shutil.which", return_value="vim"),
            patch("subprocess.run", side_effect=vim),
            patch.multiple(curses, **{
                name: DEFAULT
                for name in ("curs_set", "def_prog_mode", "endwin", "reset_prog_mode")
            }),
            patch.object(screen, "clearok", create=True),
        ):
            interact(screen, state)
        self.assertEqual(len(paths), 2)
        self.assertEqual(paths[0], paths[1])
        self.assertIn("16* eternal life", screen.output)
        self.assertTrue(any("Personal note unchanged" in line for line in screen.output))

    def test_note_indicator_requires_saved_content_and_survives_reopening(self):
        folder = self.path.with_suffix(".notes")
        folder.mkdir()
        (folder / "43003016-A.txt").write_text("John 3:16 [A] eternal life\n\n")
        (folder / "43003017-A.txt").write_text("John 3:17 [A] life and works\n\nMy note\n")
        state = State(self.db, ["A"], "John 3:16")
        screen = Screen("mq", (12, 60))
        with patch.object(curses, "curs_set"):
            interact(screen, state)
        self.assertNotIn("16* eternal life", screen.output)
        self.assertIn("17* life and works", screen.output)

    def test_search_match_style(self):
        state = State(self.db, ["A"])
        screen = Screen('/"eternal life"\n\nq', (15, 13))
        with (
            patch.object(curses, "curs_set"),
            patch.object(curses, "has_colors", return_value=False),
        ):
            interact(screen, state)
        matched = [
            (y, x, text)
            for y, x, text, attr in screen.paint
            if attr & curses.A_UNDERLINE
        ]
        self.assertIn((7, 4, "eternal"), matched)
        self.assertIn((8, 4, "life"), matched)
        # Wrapped matches in the preview stay aligned after the number gutter.
        self.assertIn((3, 2, "eternal"), matched)
        self.assertIn((4, 2, "life"), matched)
        self.assertNotIn((8, 0, "life and"), matched)
        self.assertEqual(state.rows(("A",), state.k)[0][1], "eternal life")

    def test_replacing_an_active_preview_interrupts_the_old_query(self):
        from threading import Event
        from search_preview import PreviewWorker

        started = Event()
        real_search = library.search

        def slow_search(db, versions, query, *args, **kwargs):
            if query == "obsolete":
                started.set()
                db.execute("""WITH RECURSIVE numbers(n) AS (
                    VALUES(1) UNION ALL SELECT n+1 FROM numbers WHERE n<100000000
                ) SELECT sum(n) FROM numbers""").fetchone()
            return real_search(db, versions, query, *args, **kwargs)

        worker = PreviewWorker(self.path)
        try:
            with patch.object(library, "search", side_effect=slow_search):
                worker.start(("A",), "obsolete", None, "exact")
                old = worker.future
                self.assertTrue(started.wait(timeout=3))
                worker.start(("A",), "eternal life", None, "exact")
                hits, counts = worker.future.result(timeout=3)
                self.assertEqual((len(hits), counts.verses), (1, 1))
                with self.assertRaisesRegex(sqlite3.OperationalError, "interrupt"):
                    old.result()
        finally:
            worker.close()

    def test_full_search_totals(self):
        self.f.write_text(
            "".join(f"John 1:{n} sea of glass, sea of glass.\n" for n in range(1, 121))
        )
        library.install(self.db, self.f, "B")
        self.f.write_text("John 1:1 sea of glass")
        library.install(self.db, self.f, "C")
        state = State(self.db, ["B", "C"])
        phrase = '"sea of glass"'
        preview, counts = state.preview(phrase)
        self.assertEqual(len(preview), 101)
        self.assertEqual(counts, (241, 120))
        self.assertEqual(
            self.cli("search", phrase, "-V", "B,C", "--limit", "1", "--count").stdout,
            b"241 hits in 120 verses\n",
        )
        self.assertEqual(
            library.search_counts(self.db, ["B", "C"], phrase, "Jn1:2-3"), (4, 2)
        )
        self.assertEqual(state.preview("absent")[1], (0, 0))
        screen = Screen("/" + phrase + "\x06\nRjq\x1bq", (15, 80))
        with patch.object(curses, "curs_set"):
            interact(screen, state)
        for mode in ("SEARCH", "NORMAL · RESULTS"):
            self.assertTrue(
                any(
                    line.startswith(mode + "  241 hits in 120 verses")
                    for line in screen.output
                )
            )

    def test_word_position_across_verses(self):
        self.f.write_text(
            "John 1:1 aa bb cc dd ee\nJohn 1:2 only two\nJohn 2:1 one two three four five"
        )
        library.install(self.db, self.f, "B")
        state = State(self.db, ["B"])
        screen = Screen(["4", "w", "KEY_DOWN", "j", "2", "k", "q"], (15, 70))
        with patch.object(curses, "curs_set"):
            interact(screen, state)
        self.assertEqual(
            [
                line.split("   ")[0]
                for line in screen.output
                if line.startswith("Word ")
            ],
            ["Word 4: dd", "Word 2: two", "Word 4: four", "Word 4: four", "Word 4: dd"],
        )

    def test_selected_word_overlay(self):
        self.f.write_text("John 1:1 漢字 token tail token end")
        library.install(self.db, self.f, "B")
        state = State(self.db, ["B"])

        def render(keys, size):
            screen = Screen(keys + "q", size)
            with (
                patch.object(curses, "curs_set"),
                patch.object(curses, "has_colors", return_value=False),
            ):
                interact(screen, state)
            return screen

        screen = render("/token\n\nwwwwb", (15, 70))
        # Only the selected occurrence gets the word cursor. Both occurrences
        # retain their search underline. Columns are measured in terminal cells.
        selected = {
            (x, text)
            for y, x, text, attr in screen.paint
            if y == 7 and attr == curses.A_BOLD | curses.A_UNDERLINE
        }
        self.assertEqual(selected, {(9, "token"), (20, "token")})
        self.assertEqual(screen.rows[7], ("tail", curses.A_BOLD))
        screen = render("b", (9, 13))
        self.assertEqual(screen.rows[4], ("end", curses.A_BOLD))

    def test_fts_highlight_positions(self):
        from layout import columns, differences, display_wrap

        self.f.write_text("John 1:1 ⟦ literal ⟧ 漢字 café life café lives")
        library.install(self.db, self.f, "B")
        body = library.search(self.db, ["B"], '"cafe life" OR liv*', highlight=True)[0][
            2
        ]

        def marked(text):
            return [text[a:b] for a, b in getattr(text, "spans", ())]

        self.assertEqual(marked(body), ["café life", "lives"])
        self.assertTrue(body.startswith("⟦ literal ⟧"))
        pieces = list(display_wrap(body, 3))
        self.assertEqual(
            "".join(hit for piece in pieces for hit in marked(piece)), "cafélifelives"
        )
        self.assertEqual(
            marked(next(columns([("A", "one"), ("B", body)], 100))),
            ["café life", "lives"],
        )
        self.assertEqual(marked(differences("different", body)), ["café life", "lives"])

    def test_v5_upgrade_rebuilds_search_indexes(self):
        path = self.path.with_name("v5.db")
        legacy = sqlite3.connect(path)
        self.addCleanup(legacy.close)
        legacy.executescript(library.SCHEMA)
        indexes = [("idx", "unicode61", "verse")]
        if library.has_substring_index(self.db):
            indexes.append(("substring_idx", "trigram", "substring"))
        for index, tokenizer, trigger in indexes:
            legacy.executescript(f"""
                CREATE VIRTUAL TABLE {index} USING
                    fts5(text,content='verses',content_rowid='rowid',tokenize='{tokenizer}');
                CREATE TRIGGER {trigger}_add AFTER INSERT ON verses BEGIN
                    INSERT INTO {index}(rowid,text) VALUES(new.rowid,new.text);
                END;
                CREATE TRIGGER {trigger}_del AFTER DELETE ON verses BEGIN
                    INSERT INTO {index}({index},rowid,text)
                    VALUES('delete',old.rowid,old.text);
                END;
            """)
        legacy.execute("PRAGMA user_version=5")
        verse = "ὁ λόγος"
        self.f.write_text(f"John 1:1 {verse}\n", encoding="utf-8")
        library.install(legacy, self.f, "Greek")
        self.assertEqual(
            legacy.execute("SELECT count(*) FROM idx WHERE idx MATCH 'λογ*'").fetchone(),
            (0,),
        )
        legacy.close()

        db = library.connect(path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 7)
        self.assertEqual(library.has_substring_index(db), len(indexes) == 2)
        for query, expected in (("λογ*", "λόγος"), ("ογος", "όγος")):
            with self.subTest(query=query):
                [(k, version, result)] = library.search(
                    db, ["Greek"], query, highlight=True
                )
                self.assertEqual((k, version, result), (43001001, "Greek", verse))
                self.assertEqual([result[a:b] for a, b in result.spans], [expected])

        self.f.write_text("John 1:1 ἀγάπη\n", encoding="utf-8")
        library.install(db, self.f, "Greek", replace=True)
        for query in ("λογ*", "ογος"):
            self.assertEqual(library.search(db, ["Greek"], query), [])
        for query in ("αγα*", "γαπη"):
            self.assertEqual(
                library.search(db, ["Greek"], query), [(43001001, "Greek", "ἀγάπη")]
            )

    def test_greek_search_ignores_accents_and_breathing_marks(self):
        verse = "ὁ λόγος καὶ ὀ λο\u0301γος"
        self.f.write_text(f"John 1:1 {verse}\nJohn 1:2 λοῦγος\nJohn 1:3 λόγος")
        library.install(self.db, self.f, "Greek")

        for query, marks in (
            ('"ο λογος"', ["ὁ λόγος", "ὀ λο\u0301γος"]),
            ("λογ*", ["λόγος", "λο\u0301γος"]),
            ("ὄγος", ["όγος", "ο\u0301γος"]),
            ("ο\u0301γ", ["όγ", "ο\u0301γ"]),
        ):
            with self.subTest(query=query):
                [(k, _, result)] = library.search(
                    self.db, ["Greek"], query, "John 1:1", highlight=True
                )
                self.assertEqual(label(k), "John 1:1")
                self.assertEqual(result, verse)
                self.assertEqual([result[a:b] for a, b in result.spans], marks)
                self.assertEqual(
                    library.search_counts(self.db, ["Greek"], query, "John 1:1"),
                    (2, 1),
                )

        rows = library.search(self.db, ["Greek"], "λογος")
        self.assertEqual(rows[0][2], "λόγος")
        for mode, query in (
            ("regex", r"\bὃ λογος"),
            ("glob", "λογ*"),
            ("fuzzy", "λόγος"),
        ):
            with self.subTest(mode=mode):
                result = self.cli(
                    "search", query, "-V", "Greek", "--mode", mode,
                    "--tolerance", "0", "--in", "John 1:1", "--count",
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(b"2 hits in 1 verse", result.stdout)

    def test_word_alignment(self):
        item = {
            "term": "term",
            "kind": "lexicon",
            "body": "synthetic definition",
            "references": [
                {
                    "version": "A",
                    "ref": "Gn1:1",
                    "position": 1,
                    "surface": "λόγος",
                    "morph": "N",
                }
            ],
        }
        self.f.write_text(json.dumps(item))
        study.load(self.db, self.f, "aligned", "synthetic", "test")
        self.assertEqual(study.annotations(self.db, "A", 1001001, 1)[0][-1], "λόγος")
        self.assertFalse(study.annotations(self.db, "A", 1001001, 2))
        item["references"][0]["position"] = 2
        self.f.write_text(json.dumps(item))
        with self.assertRaisesRegex(ValueError, "match"):
            study.load(self.db, self.f, "invalid", "synthetic", "test")
        self.assertFalse(
            self.db.execute("SELECT * FROM resources WHERE id='invalid'").fetchall()
        )

    def test_exact_ranking(self):
        self.f.write_text(
            "John 1:1 life before eternal\nJohn 1:2 with eternal life\nJohn 1:3 eternal life\nJohn 1:4 lifetimes\nJohn 1:5 lifa"
        )
        library.install(self.db, self.f, "Rank")
        state = State(self.db, ["Rank"])
        query = "eternal life"
        self.assertEqual([k % 1000 for k, _, _ in state.find(query)], [3, 2, 1])
        self.assertIn(
            b"John 1:3", self.cli("search", query, "-V", "Rank", "--limit", "1").stdout
        )
        self.assertEqual([k % 1000 for k, _, _ in state.find("lif*")], [1, 2, 3, 4, 5])
        self.assertEqual([k % 1000 for k, _, _ in state.find("lifa*")], [5])
        state.sort = "reference"
        self.assertEqual(state.find(query, 1)[0][0] % 1000, 1)
        self.assertIn(
            b"John 1:5",
            self.cli(
                "search", "lifa", "-V", "Rank", "--mode", "fuzzy", "--limit", "1"
            ).stdout,
        )

    def test_search_modes(self):
        for mode, query in [("fuzzy", "warks"), ("glob", "w?r*s"), ("regex", "w.rks")]:
            result = self.cli("search", query, "--mode", mode, "--in", "John 4")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b"John 4:1", result.stdout)
            count = self.cli(
                "search",
                query,
                "--mode",
                mode,
                "--count",
                "--in",
                "John 4",
                "--format",
                "jsonl",
            )
            self.assertEqual(json.loads(count.stdout), {"hits": 1, "verses": 1})
        self.assertEqual(self.cli("search", "[", "--mode", "regex").returncode, 2)

    def test_resource(self):
        self.f.write_text(
            json.dumps(
                {
                    "term": "λόγος",
                    "kind": "lexicon",
                    "body": "test",
                    "references": [{"version": "A", "ref": "Jn3:16", "morph": "N"}],
                }
            )
            + "\n"
        )
        study.load(self.db, self.f, "demo", "synthetic", "test")
        self.assertTrue(study.lookup(self.db, "λόγος"))
        self.assertFalse(study.lookup(self.db, "missing"))
        self.assertEqual(
            study.occurrences(self.db, "λόγος", "A", "John", "N"), [(43003016,)]
        )
        self.f.write_text("Gen 1:1 changed")
        with self.assertRaises(ValueError):
            library.install(self.db, self.f, "A", replace=True)


@unittest.skipUnless(
    os.getenv("RCV_FIXTURE"), "set RCV_FIXTURE to the private text file"
)
class RealImport(unittest.TestCase):
    def test_complete_file(self):
        f = Path(os.environ["RCV_FIXTURE"])
        self.assertEqual(f.stat().st_size, 4478035)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "library.db"
            db = library.connect(path)
            self.addCleanup(db.close)
            self.assertEqual(library.install(db, f, "RcV"), (31103, []))
            self.assertEqual(
                db.execute(
                    "SELECT count(distinct k/1000000),count(*) FROM verses"
                ).fetchone(),
                (66, 31103),
            )
            for ref in ("Gen1:1", "Rev22:21"):
                self.assertTrue(list(library.passage(db, "RcV", bounds(ref))))
            data = f.read_bytes()
            expected = []
            for line in data.decode().splitlines():
                ref, text = re.match(r"(.+? \d+:\d+) (.*)", line).groups()
                if re.search(r"\beternal\W+life\b", text, re.IGNORECASE):
                    expected.append(bounds(ref)[0])
            self.assertEqual(
                [k for k, _, _ in library.search(db, ["RcV"], '"eternal life"')],
                sorted(expected),
            )
            actual = subprocess.check_output(
                [sys.executable, str(ROOT / "ui.py"), "export", "RcV"],
                env=dict(os.environ, BVIM_DB=str(path)),
            )
            self.assertEqual(actual, data)


class LayoutTest(unittest.TestCase):
    def test_cells(self):
        from layout import columns, differences, width, wrap

        for n in (3, 7, 19, 60):
            lines = list(wrap("אב שָׁלוֹם 漢字漢字漢字", n))
            self.assertTrue(all(width(s) <= n for s in lines))
        self.assertIn("│", next(columns([("A", "שלום"), ("B", "words")], 80)))
        self.assertEqual(differences("one two", "one three"), "one [-two-] [+three+]")
