"""Keyboard reader. Screen-independent State also drives workflow benchmarks."""

from __future__ import annotations

import curses
import json
import os
import re
import sqlite3
import sys
import termios
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from functools import lru_cache, partial
from itertools import islice
from pathlib import Path
from typing import NamedTuple

import bundles
import lexical
import pronunciations
from search_preview import matching_rows, PreviewWorker
import study
import study_workspace
import styled
import themes
from layout import column_capacity, columns, differences, display_wrap
from layout import width as cell_width
from lexpane import JumpHistory, LexicalLocation, QuitReader
from library import (
    SearchCounts,
    bookmarks,
    edition,
    passage,
    scopes,
    search,
    toggle_bookmark,
)
from listnav import ListNavigation
from refs import (
    bounds,
    choices,
    label,
    launch_target,
    names,
    note_reference_query,
    normalize_reference,
    parts,
    scope_reference,
)

ENTER = ("\n", "\r", "KEY_ENTER")
SEARCH_PREVIEW_LIMIT = 101


@lru_cache(maxsize=1)
def study_layout(items, width):
    rows = []
    words = []
    note_starts = []
    for entry, item in enumerate(items):
        note_starts.append(len(rows))
        for paragraph in item.splitlines() or [""]:
            for line in display_wrap(paragraph, width):
                words.extend(
                    (len(rows), word.start(), word.end())
                    for word in re.finditer(r"\S+", line)
                )
                rows.append((entry, line))
    return rows, words, note_starts


STUDY_KEYS = "]/[ next/prev note  / preview refs  j/k line  Ctrl-D/U half-page  w/b word  Enter inspect  Esc back"

BIBLE_HUB_SECTIONS = {
    "lex": "text",
    "lexicon": "text",
    "par": "parallel",
    "parallel": "parallel",
}
NAVIGATION_LIMIT = 100
WORKSPACE_PANELS = {"NOTES", "NOTE FILTER", "LISTS", "VERSE LIST", "SESSIONS"}
READER_PANELS = {
    "BOOKMARKS", "COMPARE", "HELP", "HISTORY", "RESULTS", "STUDY", "THEME", "VERSIONS",
    *WORKSPACE_PANELS,
}


@dataclass(frozen=True)
class VerseComparison:
    origin: ReaderLocation
    rows: list


@dataclass(frozen=True)
class LexicalPanel:
    k: int
    origin: ReaderLocation
    aligned: tuple | None = None
    resume: lexical.LemmaHits | None = None
    resume_position: int | None = None
    location: LexicalLocation | None = None


class ReaderLocation(NamedTuple):
    mode: str
    items: list
    index: int
    offset: int
    preferred_word: int | None
    anchor: int | None
    message: str
    prompt: tuple
    study: tuple
    study_navigation: ListNavigation
    list_navigation: ListNavigation
    marks: set
    results: tuple
    lexical: LexicalPanel | None
    comparison: VerseComparison | None

    def copy(self):
        panel = self.lexical
        if panel is not None and panel.location is not None:
            panel = replace(panel, location=panel.location.copy())
        return self._replace(
            study_navigation=self.study_navigation.copy(),
            list_navigation=self.list_navigation.copy(),
            marks=self.marks.copy(),
            lexical=panel,
        )


class ViewJump(NamedTuple):
    """A session view attached to one edge of the jump list."""

    view: ReaderLocation | None
    panel_only: bool


def navigation_timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def navigation_time(timestamp):
    return timestamp[:19].replace("T", " ") + " UTC" if timestamp else "time unavailable"


class State:
    def __init__(self, db, versions, ref=""):
        self.db = db
        self.indices = {}
        self.rows = lru_cache(maxsize=512)(self._rows)
        self.scope = None
        self.sort = "exact"
        self.back, self.forward = [], []
        self.visited_at = navigation_timestamp()
        self.undo_locations, self.redo_locations = [], []
        self.hits, self.hit = [], 0
        self.occurrences = None
        self.occurrence_position = None
        self.result_summary = ""
        self.result_query = None
        self.highlights = {}
        self.anchor = None
        self.set_versions(versions)
        saved = db.execute(
            "SELECT value FROM settings WHERE key=?", ("last:" + self.versions[0],)
        ).fetchone()
        if ref:
            self.i = self.resolve(ref)
        elif saved:
            key = int(saved[0])
            i = bisect_left(self.keys, key)
            if i < len(self.keys) and self.keys[i] == key:
                self.i = i

    def set_versions(self, versions):
        versions = tuple(dict.fromkeys(edition(self.db, v) for v in versions))
        if versions not in self.indices:
            if 1 <= len(versions) <= 16:
                # Merge the sorted keys from each edition's (version, k) index.
                query = " UNION ".join(
                    "SELECT k FROM verses WHERE version=?" for _ in versions
                )
            else:
                # Keep the query flat for very large edition lists.
                holders = ",".join("?" for _ in versions)
                query = f"SELECT DISTINCT k FROM verses WHERE version IN ({holders})"
            self.indices[versions] = [
                k for (k,) in self.db.execute(query + " ORDER BY k", versions)
            ]
        self.versions = versions
        self.keys = self.indices[versions]
        self.i = 0

    @property
    def k(self):
        return self.keys[self.i]

    def resolve(self, ref):
        ref = ref.strip()
        if re.match(r"^\d+(?:\s*[:.]|\s+\d)", ref):
            ref = names[self.k // 1000000] + " " + ref
        if ref.isdecimal():
            ref = label(self.k).rsplit(":", 1)[0] + ":" + ref
        lo, hi = bounds(ref)
        i = bisect_left(self.keys, lo)
        if (
            i == len(self.keys)
            or self.keys[i] > hi
            or (lo % 1000 and self.keys[i] != lo)
        ):
            raise ValueError("Reference unavailable in selected editions")
        return i

    def jump(self, versions, k):
        old = self.versions, self.k
        self.set_versions(versions)
        self.i = bisect_left(self.keys, k)
        if self.i >= len(self.keys) or self.k != k:
            self.restore(old)
            raise ValueError("Reference unavailable in selected editions")
        if old != (self.versions, k):
            self.remember_jump((*old, self.visited_at))
        self.anchor = None

    def cycle_version(self):
        version = self.versions[0]
        target = self.db.execute(
            """SELECT name FROM editions
               WHERE name <> ? AND EXISTS (
                   SELECT 1 FROM verses WHERE version = editions.name AND k = ?
               )
               ORDER BY name <= ?, name LIMIT 1""",
            (version, self.k, version),
        ).fetchone()
        if target is None:
            return False
        self.jump(target, self.k)
        return True

    def comparison_rows(self):
        rows = self.db.execute(
            """SELECT name, text FROM editions CROSS JOIN verses
               WHERE version = name AND k = ? ORDER BY name""",
            (self.k,),
        )
        active = {name: i for i, name in enumerate(self.versions)}
        return sorted(rows, key=lambda row: active.get(row[0], len(active)))

    def restore(self, target):
        versions, k = target
        self.set_versions(versions)
        self.i = bisect_left(self.keys, k)
        self.anchor = None

    def remember_jump(self, location):
        self.back.append(location)
        self.visited_at = navigation_timestamp()
        self.forward.clear()

    def history(self, back, view=None):
        src, dst = (self.back, self.forward) if back else (self.forward, self.back)
        if src:
            versions, k, stamp, *views = src.pop()
            target = views[0] if views else ViewJump(None, False)
            dst.append(
                (self.versions, self.k, self.visited_at, ViewJump(view, target.panel_only))
            )
            self.visited_at = stamp
            self.restore((versions, k))
            return target.view

    @staticmethod
    def verse_jumps(stack):
        return [row[:3] for row in stack if len(row) == 3 or not row[3].panel_only]

    def load_navigation(self):
        settings = dict(
            self.db.execute(
                "SELECT key,value FROM settings WHERE key IN ('navigation_history','history')"
            )
        )
        saved = json.loads(settings.get("navigation_history", "{}"))
        if not saved:
            legacy = json.loads(settings.get("history", "[]"))
            saved = {"back": legacy[:-1], "current": legacy[-1] if legacy else None}
        installed = {
            name.casefold(): name
            for (name,) in self.db.execute("SELECT name FROM editions")
        }

        def available(location):
            if not isinstance(location, list) or len(location) not in (2, 3):
                return None
            versions, key, *timestamps = location
            stamp = timestamps[0] if timestamps and isinstance(timestamps[0], str) else None
            if not versions or not isinstance(versions, list) or type(key) is not int:
                return None
            if any(
                not isinstance(v, str) or v.casefold() not in installed
                for v in versions
            ):
                return None
            versions = tuple(installed[v.casefold()] for v in versions)
            if any(
                next(passage(self.db, version, (key, key)), None)
                for version in versions
            ):
                return versions, key, stamp
            return None

        for name in ("back", "forward", "undo_locations", "redo_locations"):
            targets = getattr(self, name)
            for location in saved.get(name, [])[-NAVIGATION_LIMIT:]:
                target = available(location)
                if target is not None:
                    targets.append(target if name in ("back", "forward") else target[:2])
        current = available(saved.get("current"))
        if current is not None:
            if current[:2] == (self.versions, self.k):
                self.visited_at = current[2]
            else:
                self.back.append(current)
                self.undo_locations.append(current[:2])
                self.forward.clear()
                self.redo_locations.clear()

    def save_navigation(self):
        current = self.versions, self.k
        saved = {
            "back": self.verse_jumps(self.back)[-NAVIGATION_LIMIT:],
            "forward": self.verse_jumps(self.forward)[-NAVIGATION_LIMIT:],
            "undo_locations": self.undo_locations[-NAVIGATION_LIMIT:],
            "redo_locations": self.redo_locations[-NAVIGATION_LIMIT:],
        }
        saved["current"] = (*current, self.visited_at)
        self.db.executemany(
            "INSERT OR REPLACE INTO settings VALUES(?,?)",
            (
                ("navigation_history", json.dumps(saved)),
                ("history", json.dumps([row[:2] for row in [*saved["back"], current][-NAVIGATION_LIMIT:]])),
            ),
        )

    def _rows(self, versions, k):
        return [
            (v, next((text for _, text in passage(self.db, v, (k, k))), "[missing]"))
            for v in versions
        ]

    def motion(self, key, count):
        if key in ("j", "k"):
            self.i = max(
                0, min(len(self.keys) - 1, self.i + count * (1 if key == "j" else -1))
            )
            return
        unit = 1000 if key in "hl" else 1000000
        i = self.i
        for _ in range(min(count, len(self.keys))):
            group = self.keys[i] // unit
            if key in "l]":
                dest = bisect_left(self.keys, (group + 1) * unit)
                if dest >= len(self.keys):
                    break
            else:
                previous = bisect_left(self.keys, group * unit) - 1
                if previous < 0:
                    break
                dest = bisect_left(self.keys, self.keys[previous] // unit * unit)
            i = dest
        self.jump(self.versions, self.keys[i])

    def find(self, query, limit=-1):
        return search(
            self.db,
            self.versions,
            query,
            self.scope,
            limit,
            highlight=True,
            sort=self.sort,
        )

    def prompt_history(self, setting):
        row = self.db.execute(
            "SELECT value FROM settings WHERE key=?", (setting,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def remember_prompt(self, setting, text):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            recent = [
                text,
                *(item for item in self.prompt_history(setting) if item != text),
            ]
            self.db.execute(
                "INSERT OR REPLACE INTO settings VALUES(?, ?)",
                (setting, json.dumps(recent[:100])),
            )

    def search_history(self):
        return self.prompt_history("search_history")

    def remember_search(self, query):
        self.remember_prompt("search_history", query)

    def preview(self, query):
        hits, counts = matching_rows(self.db, self.versions, query, self.scope, self.sort)
        return hits[:SEARCH_PREVIEW_LIMIT], counts

    def set_hits(self, hits, *, query=None, text_search=False):
        self.result_summary = (
            str(SearchCounts.from_highlights(hits))
            if query is not None or text_search
            else f"{len(hits)} linked verses"
        )
        self.result_query = query
        self.occurrences = None
        self.occurrence_position = None
        self.hits = hits
        self.hit = 0
        self.highlights = {
            (k, v): text for k, v, text in hits if isinstance(text, styled.MatchedText)
        }

    def linked_verses(self, term, resource=None, *, original=False):
        version = self.versions[0]
        if original or (resource is None and lexical.has_tokens(self.db, term)):
            return lexical.passage_hits(self.db, term, version, self.scope)
        return [
            (k, version, self.rows((version,), k)[0][1])
            for (k,) in study.occurrences(
                self.db, term, version, scope=self.scope, resource=resource
            )
        ]

    def set_scope(self, value):
        value = scope_reference(value or "", self.k)
        scopes(value)
        self.scope = value or None

    def selected_rows(self, anchor=None):
        first, last = sorted(
            (anchor if anchor is not None else self.i, self.i)
        )
        for k in self.keys[first : last + 1]:
            for version, text in self.rows(self.versions, k):
                yield k, version, text

    def selected_text(self):
        return "\n".join(
            f"{label(k)} [{version}] {text}"
            for k, version, text in self.selected_rows(self.anchor)
        )

    def save_session(self, name, query, display=None):
        with self.db:
            study_workspace.write_entry(self.db, "session", name, {
                "versions": self.versions, "verse": self.k, "scope": self.scope,
                "query": query, "sort": self.sort, "display": display or {},
            })

    def open_session(self, name):
        saved = study_workspace.read_entry(self.db, "session", name)
        if saved is None:
            raise ValueError(f"Unknown study session {name!r}")
        versions = tuple(edition(self.db, version) for version in saved["versions"])
        k, scope, query, sort = (saved[key] for key in ("verse", "scope", "query", "sort"))
        hits = search(self.db, versions, query, scope, highlight=True, sort=sort) if query else []
        self.jump(versions, k)
        self.scope, self.sort = scope, sort
        self.set_hits(hits, query=query)
        self.hit = next((i for i, (key, _, _) in enumerate(hits) if key == k), 0)

        return saved.get("display", {})

    def accept(self, i):
        if self.hits:
            index = i % len(self.hits)
            if self.hits[index][0] != self.hits[self.hit][0]:
                self.occurrence_position = None
            self.hit = index
            k, v, _ = self.hits[self.hit]
            self.jump(self.versions if v in self.versions else [v], k)

    def accept_occurrence(self, selection):
        hit, occurrences = selection
        self.set_hits(occurrences.passages(self.versions))
        self.occurrences = occurrences
        self.accept(bisect_left(self.hits, (hit["k"],)))
        self.occurrence_position = hit["position"]

    def occurrence_preview(self, k):
        for version in self.versions:
            row = next(passage(self.db, version, (k, k)), None)
            if row is not None:
                return f"{version}  {' '.join(row[1].split())}"
        return "Verse unavailable in selected translations"


def completions(state, buf):
    cmd, sep, arg = buf.partition(" ")
    if sep and cmd in ("versions", "v", "use"):
        prefix, comma, tail = arg.rpartition(",")
        return [
            cmd + " " + prefix + comma + name
            for (name,) in state.db.execute("SELECT name FROM editions ORDER BY name")
            if name.casefold().startswith(tail.strip().casefold())
        ]
    if sep and cmd in ("lookup", "occ"):
        return [
            cmd + " " + term
            for (term,) in state.db.execute(
                "SELECT DISTINCT term FROM entries WHERE instr(lower(term),lower(?))>0 ORDER BY length(term),term LIMIT 12",
                (arg,),
            )
        ]
    if not buf or any(ch.isdigit() for ch in buf.lstrip("123")):
        return []
    commands = [
        c + " "
        for c in ("versions", "use", "lookup", "occ", "scope", "sort", "theme")
        if c.startswith(buf.casefold())
    ]
    commands.extend(
        c for c in (
            "help", "history", *BIBLE_HUB_SECTIONS, "import", "export", "show", "rec",
            "note", "notes", "list", "session",
        )
        if c.startswith(buf.casefold())
    )
    if len(commands) > 1:
        aliases = {
            "his": "history", "hist": "history", "v": "versions", "th": "theme",
            "sc": "scope", "lexicon": "lex", "parallel": "par",
        }
        recent = {}
        for position, submitted in enumerate(state.prompt_history("command_history")):
            name = submitted.partition(" ")[0].casefold()
            recent.setdefault(aliases.get(name, name), position)
        commands.sort(key=lambda option: (
            option.strip() != buf.casefold(),
            recent.get(aliases.get(option.strip(), option.strip()), len(recent) + 100),
        ))
    books = [names[i] + " " for i in choices(buf)[:8]]
    books.sort(key=lambda name: not name.casefold().startswith(buf.casefold()))
    return commands + books


def open_reader(db, versions, ref, *, mark_results=False):
    state = State(db, versions)
    query = ""
    if ref:
        limits, query = launch_target(ref)
        if limits is not None:
            ref = normalize_reference(ref)
            state.i = state.resolve(ref)
            if re.search(r"\d\s*[-–—]", ref):
                end = bisect_right(state.keys, limits[1]) - 1
                last = state.keys[end]
                if last != limits[1] and not (
                    limits[1] % 1000 == 999 and last // 1000 == limits[1] // 1000
                ):
                    raise ValueError(f"Unavailable endpoint {label(limits[1])}")
                state.anchor = end
    state.load_navigation()
    # ncurses reads this during initialization to distinguish Esc from arrow keys.
    os.environ.setdefault("ESCDELAY", "10")
    try:
        curses.wrapper(partial(terminal_reader, mark_results=mark_results), state, query)
    except curses.error as error:
        raise ValueError(f"Terminal initialization or input failed: {error}") from error
    finally:
        with db:
            db.execute(
                "INSERT OR REPLACE INTO settings VALUES('panes',?)",
                (json.dumps(state.versions),),
            )
            state.save_navigation()
            db.execute(
                "INSERT OR REPLACE INTO settings VALUES(?,?)",
                ("last:" + state.versions[0], str(state.k)),
            )
        state.rows.cache_clear()


def terminal_reader(win, state, query, *, mark_results=False):
    # Some terminals bind Ctrl-O to output discard even in cbreak mode.
    discard = getattr(termios, "VDISCARD", None)
    if discard is not None:
        try:
            fd = sys.stdin.fileno()
            options = termios.tcgetattr(fd)
            if options[6][discard] == b"\x0f":
                options[6][discard] = bytes((os.fpathconf(fd, "PC_VDISABLE"),))
                termios.tcsetattr(fd, termios.TCSANOW, options)
        except (OSError, ValueError, termios.error):
            pass
    worker = PreviewWorker(bundles.library_path(state.db))
    try:
        interact(win, state, query, worker=worker, mark_results=mark_results)
    finally:
        worker.close()


class Heading(str):
    """A section label drawn independently of the verse selection."""


HELP_SECTIONS = (
    (
        "Normal shortcuts",
        (
            ("j/k, ↑/↓", "Move by verse. Add a count, such as 10j."),
            ("h/l, [ / ]", "Use h/l for the previous or next chapter. Use [ or ] for the previous or next book."),
            (
                "gg / G, 16G",
                "Go to the first or last verse, or to verse 16 in this chapter.",
            ),
            ("Ctrl-D/U, Ctrl-F/B", "Move a half or full screen."),
            ("J/K", "Scroll within a wrapped verse."),
            (
                "Ctrl-O / Ctrl-I",
                "Go back or forward through verse and panel jumps. Ctrl-I also works as Tab outside command completion.",
            ),
            ("Q", "Quit the reader outside text prompts."),
            ("u / Ctrl-R", "Undo or redo cursor movement, including j/k. A counted move such as 10j is one step."),
            ("m / M", "Press m to toggle a bookmark. An underlined verse number marks it. Press M for the list in timestamp order."),
            ("Space, :note", "Edit the verse’s personal note in Vim. Press i to write, then Esc and :wq to save. An asterisk marks a saved note."),
            ("'a", "Recall an existing named mark."),
            ("/, :", "Open the search or command prompt."),
            ("n/N", "After opening a search hit, occurrence, or bookmark, go to the next or previous entry in that list."),
            ("R", "Reopen results."),
            ("v, Space, y (results)", "Select a range, mark rows, or copy results."),
            ("o", "Reopen lexicon occurrences at the last verse visited in that list."),
            ("V", "Cycle installed translations that contain the current verse."),
            ("c", "Compare this verse across installed translations. Use h/l for more columns, j/k to scroll, and Esc to return."),
            ("v, y, e", "Press v and move to select a range. Press y to copy the selected verses or e to open a copy in Vim."),
            ("w/b, Enter", "Select a word, then inspect pronunciations and linked study entries."),
            ("L", "Open offline Greek or Hebrew analysis."),
            ("#, H, z", "Toggle and remember verse numbers, headings, or spacing."),
            ("|, D", "Switch comparison layout or show wording differences."),
            ("?, Esc, q", "Open help, cancel, or quit."),
        ),
    ),
    (
        "Prompt controls",
        (
            ("↑/↓, Ctrl-P/N", "Recall older or newer commands and searches."),
            ("Ctrl-W / Ctrl-U", "Delete the preceding word or clear the prompt."),
            ("Ctrl-F/B", "Move through search previews or command suggestions."),
            ("Tab", "Cycle faint inline matches. For example, type :h and press Tab to move between matching commands."),
            (
                "Enter",
                "Run the command shown, including its faint completion. In search, Enter focuses the results list and Enter again opens the hit.",
            ),
            ("Esc", "Close the prompt."),
            ("/ on an opened search hit", "Return to its result list."),
            ("q, /, Esc in search results", "Return to the editable search prompt. If rows are selected, Esc clears the selection first."),
            ("/Jn 3:16,18; Rom 8:1", "Find several references in one search."),
            (
                "Result and study lists",
                "Use j/k, counts, gg/G, page keys, and u/Ctrl-R.",
            ),
            (
                "Study notes",
                "Use ] or [ to change notes. Press / to preview Scripture references, J/K to scroll the preview, and Enter to follow a citation. Esc returns to the same place in the note.",
            ),
        ),
    ),
    (
        "Colon commands",
        (
            (":Jn 3:16, :16", "Jump to a reference or a verse in the current chapter."),
            (
                ":scope, :sc",
                "Limit searches and concordance. Use . for this book, .. for this chapter, or no argument to clear.",
            ),
            (":sort", "Choose exact, relevance, or reference order."),
            (":use ID", "Switch translation."),
            (":help", "Open the key reference."),
            (":his / :hist / :history", "Browse navigation jumps with UTC timestamps. Press Enter to return to the selected verse and edition."),
            (":versions / :v", "Browse installed translations and press Enter to switch."),
            (":versions A,B", "Compare editions at the current verse. For example, :versions ASV,KJV opens both if installed."),
            (":import / :export", "Transfer a full library, personal notes and bookmarks, or selected study resources."),
            (":lookup TERM", "Look up a dictionary or lexical entry."),
            (":occ TERM", "Browse occurrences or linked verses."),
            (":note", "Edit the current verse’s personal note in Vim."),
            (":notes [REF]", "Browse personal notes. Press / to find a phrase, J/K to scroll the preview, and Enter to open the verse."),
            (":list [NAME]", "Browse saved verse lists. Use :list add NAME on a verse, visual range or search selection."),
            (":list export NAME", "Copy a verse list as Markdown. Append > FILE to write it to a new file."),
            (":session [NAME]", "Browse or open study sessions. Use :session save NAME to save the verse, editions, scope and search."),
            (":show", "Open the current verse in Show Words."),
            (
                ":rec",
                "Open the current verse in Holy Bible or on the Recovery Version website.",
            ),
            (":lex / :lexicon", "Open the current verse on Bible Hub’s lexicon."),
            (
                ":par / :parallel",
                "Open the current verse on Bible Hub’s parallel page.",
            ),
            (":theme / :th", "Choose a color theme."),
        ),
    ),
    (
        "Common workflows",
        (
            (
                "Find an exact phrase",
                'Type /"eternal life" and press Enter. Move with j/k and press Enter on a hit. Use n/N to continue from the reader.',
            ),
            (
                "Return to a bookmark",
                "Press m on a verse, then use M to browse bookmarks. Press Enter to open one. Use n/N to cycle through bookmarks.",
            ),
            (
                "Compare two editions",
                "Enter :versions ASV,KJV with both editions installed. Use | to switch the layout and D to show wording differences.",
            ),
            (
                "Study the original text",
                "Press L on a verse with a matching Greek or Hebrew resource. Move to a word and press Enter for its definition or o for occurrences.",
            ),
            (
                "Copy a passage",
                "Press v on the first verse, move to the last verse, and press y to copy the range with references and edition IDs.",
            ),
        ),
    ),
)
HELP = [row for title, bindings in HELP_SECTIONS for row in (Heading(title), *bindings)]
HELP_STARTS = [index for index, row in enumerate(HELP) if isinstance(row, Heading)]


def help_lines(item, width):
    if isinstance(item, Heading):
        yield item
        return
    keys, description = item
    if width < 55:
        yield from display_wrap(keys, width)
        for line in display_wrap(description, max(1, width - 2)):
            yield "  " + line
        return
    key_width = cell_width(keys)
    gutter = max(24, key_width + 2)
    for index, line in enumerate(display_wrap(description, width - gutter)):
        prefix = keys + " " * (gutter - key_width) if index == 0 else " " * gutter
        yield prefix + line


def search_result_lines(items, current, rows, width, marks=None, selection=()):
    if not items or rows <= 0:
        return
    digits = len(str(len(items)))
    marker_width = 2 if marks is not None and width >= 4 else 0
    number_width = digits + 1 if width - marker_width >= digits + 3 else 0
    indent = " " * (marker_width + number_width)

    def wrap_result(index):
        key, version, text = items[index]
        line = styled.join((f"{label(key)} [{version}] ", text))
        number = current + 1 if index == current else abs(index - current)
        selected = marks is not None and (index in marks or index in selection)
        attr = curses.A_REVERSE if index == current else 0
        for i, part in enumerate(display_wrap(line, width - len(indent))):
            if indent:
                prefix = indent
                if i == 0:
                    marker = ("* " if selected else "  ") if marker_width else ""
                    ordinal = f"{number:>{digits}} " if number_width else ""
                    prefix = marker + ordinal
                part = styled.join((prefix, part))
            yield part, attr

    active = list(islice(wrap_result(current), rows))
    above = min(rows // 2, rows - len(active))
    previous = []
    for index in range(current - 1, -1, -1):
        if not above:
            break
        lines = list(islice(wrap_result(index), above))
        previous.append(lines)
        above -= len(lines)

    for lines in reversed(previous):
        yield from lines
        rows -= len(lines)
    yield from active
    rows -= len(active)
    for index in range(current + 1, len(items)):
        if not rows:
            break
        for line in islice(wrap_result(index), rows):
            yield line
            rows -= 1


def verse_lines(
    s, i, width, numbers, changes, headings, parallel, expanded, word=None,
    bookmarked=False, has_note=False,
):
    k = s.keys[i]
    lines = []
    rows = [(v, s.highlights.get((k, v), text)) for v, text in s.rows(s.versions, k)]
    if i == s.i and word is not None:
        version, text = rows[0]
        rows[0] = version, styled.select_word(text, word)
    if changes and len(rows) > 1:
        rows = [rows[0]] + [
            (
                v,
                differences(rows[0][1], t)
                if t != "[missing]" and rows[0][1] != "[missing]"
                else t,
            )
            for v, t in rows[1:]
        ]
    if headings and (i == 0 or s.keys[i - 1] // 1000 != k // 1000):
        book, chapter, _ = parts(k)
        book_start = i == 0 or s.keys[i - 1] // 1000000 != book
        chapter_title = f"Chapter {chapter}"
        if book_start:
            lines.extend(
                Heading(line)
                for line in display_wrap(names[book].upper(), max(1, width - 2))
            )
        else:
            chapter_title = f"{names[book]} · {chapter_title}"
            if len(chapter_title) > width - 2:
                chapter_title = f"{names[book]} {chapter}"
        lines.extend(
            Heading(line) for line in display_wrap(chapter_title, max(1, width - 2))
        )
    first_verse_line = len(lines)
    available = max(1, width - 2)
    number_label = str(k % 1000) if numbers else ""
    gutter_label = number_label + ("*" if has_note else "")
    gutter = f"{gutter_label:<3} " if gutter_label else ""

    def underline_number(line):
        if not bookmarked or not number_label:
            return line
        number = styled.MatchedText(
            line, getattr(line, "spans", ()), getattr(line, "selected", ())
        )
        number.bookmark_number = len(number_label)
        return number

    if gutter and available < len(gutter) + 2:
        lines.append(underline_number(gutter.rstrip()))
        gutter = ""
    body_width = available - len(gutter)
    indent = " " * len(gutter)

    def verse_row(n, line):
        if n:
            return styled.join((indent, line))
        line = styled.join((gutter, line))
        return underline_number(line) if gutter else line

    if parallel and len(rows) > 1:
        body = columns(rows, body_width)
        lines.extend(verse_row(n, line) for n, line in enumerate(body))
    else:
        for v, text in rows:
            body = styled.join((f"[{v}] ", text)) if len(rows) > 1 else text
            lines.extend(
                verse_row(n, line)
                for n, line in enumerate(display_wrap(body, body_width))
            )
    if expanded:
        lines.append("")
    if i == s.i and word is not None:
        first_verse_line = next(
            (n for n, line in enumerate(lines) if getattr(line, "selected", ())),
            first_verse_line,
        )
    return lines, first_verse_line


def draw_passage(s, put, height, offset, render):
    middle = height // 2
    active, first = render(s.i)
    scroll_lines = len(active) - first
    focus = first + min(offset, scroll_lines - 1)
    selected_from, selected_to = sorted((s.i, s.i if s.anchor is None else s.anchor))
    visible = 0

    def draw(i, lines, top):
        attr = curses.A_REVERSE if selected_from <= i <= selected_to else 0
        for row in range(max(1, top), min(height - 1, top + len(lines))):
            line = lines[row - top]
            put(row, line, curses.A_BOLD if isinstance(line, Heading) else attr)

    top = middle - focus
    draw(s.i, active, top)
    visible += 1
    bottom = top + len(active)
    for i in range(s.i - 1, -1, -1):
        if top <= 1:
            break
        lines, _ = render(i)
        top -= len(lines)
        draw(i, lines, top)
        visible += 1
    for i in range(s.i + 1, len(s.keys)):
        if bottom >= height - 1:
            break
        lines, _ = render(i)
        draw(i, lines, bottom)
        bottom += len(lines)
        visible += 1
    return visible, scroll_lines


def copy_to_clipboard(text):
    import shutil
    import subprocess

    tool = next(
        (name for name in ("pbcopy", "wl-copy", "xclip") if shutil.which(name)),
        None,
    )
    if tool is None:
        raise ValueError("Install pbcopy, wl-copy or xclip")
    args = [tool, "-selection", "clipboard"] if tool == "xclip" else [tool]
    try:
        subprocess.run(args, input=text.encode("utf-8"), check=True)
    except subprocess.SubprocessError as error:
        raise ValueError(str(error)) from error


def personal_note_path(library_path, version, k):
    if not library_path.name:
        raise ValueError("Personal notes require a library file")
    return bundles.note_file(library_path, version, k)


def edit_in_vim(win, db, text, *, note=None):
    import shutil
    import subprocess
    import tempfile

    vim = shutil.which("vim")
    if not vim:
        raise ValueError("Vim is unavailable on PATH")
    library_path = Path(db.execute("PRAGMA database_list").fetchone()[2])
    if note is None:
        edits = library_path.parent / "edits"
        edits.mkdir(mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix="bvim-",
            suffix=".txt",
            dir=edits,
            delete=False,
        ) as draft:
            draft.write(text + "\n")
        path = Path(draft.name)
    else:
        version, k = note
        path = personal_note_path(library_path, version, k)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8") as file:
                file.write(f"{label(k)} [{version}] {text}\n\n")
        except FileExistsError:
            pass
        original = path.read_bytes()
    description = "Personal note" if note is not None else "Editable copy"
    curses.def_prog_mode()
    curses.endwin()
    try:
        subprocess.run([vim, *(["+"] if note is not None else []), str(path)], check=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f"Vim failed. {description}: {path}") from error
    finally:
        curses.reset_prog_mode()
        win.clearok(True)
    if note is None:
        return f"Editable copy · use :note for personal notes · {path}"
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        content = b""
    reference = f"{label(k)} [{version}]"
    if bundles.has_note(content, version, k, text):
        status = "unchanged" if content == original else "saved"
        return f"Personal note {status} · {reference} · :notes to browse"
    return "No note text saved · Press i in Vim, then Esc and :wq"


def open_recovery_app(k, previous):
    import subprocess

    if sys.platform != "darwin":
        return False
    book, chapter, verse = parts(k)
    name = names[book].replace(" of ", "of").replace(" ", "")
    if name[0].isdigit():
        prefix = {"1": "F", "2": "S", "3": "T"}[name[0]] + name[1:3]
    else:
        prefix = {57: "Phm", 65: "Jde"}.get(book, name[:3])
    base = "https://text.recoveryversion.bible/"
    url = f"{base}{book:02}_{name}_{chapter}.htm#{prefix}{chapter}-{verse}"
    links = [url]
    if previous is not None and previous != k and parts(previous)[:2] == (book, chapter):
        # Holy Bible can ignore a different verse in the chapter it already has open.
        other = (
            "55_2Timothy_4.htm#STi4-2"
            if (book, chapter) == (55, 3)
            else "55_2Timothy_3.htm#STi3-16"
        )
        links.insert(0, base + other)
    try:
        for link in links:
            subprocess.run(
                ["open", "-a", "Holy Bible", link], check=True, capture_output=True
            )
    except (OSError, subprocess.CalledProcessError):
        return False
    return True


def preview_lines(title, text, width):
    yield Heading(title)
    for line in text.splitlines():
        yield from display_wrap(line, width) if line.strip() else ("",)


def interact(win, s, initial_query="", *, worker=None, mark_results=False):
    saved_theme = s.db.execute(
        "SELECT value FROM settings WHERE key='theme'"
    ).fetchone()
    theme_name = (
        saved_theme[0]
        if saved_theme and saved_theme[0] in themes.OPTIONS
        else themes.DEFAULT
    )
    palette = themes.styles(theme_name)
    if palette.background:
        win.bkgd(" ", palette.background)
    preview_summary = None
    preview_hits = None
    preview_request = None

    def finish_preview():
        nonlocal items, idx, msg, preview_hits, preview_summary
        future = worker.future
        worker.future = None
        try:
            preview_hits, counts = future.result()
        except (ValueError, OSError, sqlite3.Error) as error:
            preview_hits = None
            msg = str(error)
            return
        items, idx = preview_hits[:SEARCH_PREVIEW_LIMIT], 0
        preview_summary = str(counts)

    history_pos = 0
    history_choices = []
    history_current = 0
    recovery_app_verse = None
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    mode, buf, pending, count, msg = "NORMAL", "", "", "", ""
    items, idx, offset = [], 0, 0
    if s.anchor is not None:
        mode = "VISUAL"
    if initial_query:
        buf = initial_query
        mode = "SEARCH"
        try:
            items = s.find(buf)
            if items:
                s.set_hits(items, query=buf)
                s.remember_search(buf)
                mode = "RESULTS"
            else:
                preview_summary = str(SearchCounts(0, 0))
        except ValueError as error:
            msg = str(error)
    completion_idx = 0
    completion_options = []
    prompt_origin = None
    parent_study = None
    study_anchor = None
    study_terms = []
    citation_summary = None
    study_top, study_row, study_word = 0, 0, None
    study_navigation = ListNavigation()
    preferred_word = None
    list_mode, list_items = (mode, items) if mark_results else (None, None)
    list_navigation = ListNavigation()
    result_anchor = None
    result_marks = set(range(len(items))) if mark_results else set()
    opened_search_results = None
    bookmark_rows = bookmarks(s.db)
    bookmark_locations = {(version, k) for k, version, _ in bookmark_rows}
    opened_bookmark = None
    lexical_panel = None
    comparison = None
    library_path = Path(s.db.execute("PRAGMA database_list").fetchone()[2])

    @lru_cache(maxsize=512)
    def has_personal_note(version, k):
        if not library_path.name:
            return False
        path = personal_note_path(library_path, version, k)
        try:
            content = path.read_bytes()
        except OSError:
            return False
        text = s.rows((version,), k)[0][1]
        return bundles.has_note(content, version, k, text)

    def edit_personal_note():
        for version in s.versions:
            row = next(passage(s.db, version, (s.k, s.k)), None)
            if row is not None:
                try:
                    return edit_in_vim(win, s.db, row[1], note=(version, s.k))
                finally:
                    has_personal_note.cache_clear()
        raise ValueError("Verse unavailable")

    display = {"numbers": True, "headings": True, "expanded": False,
                        "parallel": False, "changes": False}
    for name, value in s.db.execute("SELECT key,value FROM settings WHERE key LIKE 'display:%'"):
        option = name.removeprefix("display:")
        if option in display and value in ("0", "1"):
            display[option] = value == "1"

    def verse_annotations(position=None):
        entries = study.annotations(s.db, s.versions[0], s.k, position)
        return (
            [f"{kind} · {term} ({res})  {surface or ''} {morph}  {body}"
             for term, res, kind, body, morph, surface in entries],
            [(row[0], row[1]) for row in entries],
        )

    def capture_view():
        return ReaderLocation(
            mode, items, idx, offset, preferred_word, s.anchor, msg,
            (buf, preview_summary, completion_idx, completion_options,
             history_pos, history_choices, prompt_origin, history_current),
            (study_terms, study_anchor, parent_study, citation_summary,
             study_top, study_row, study_word),
            study_navigation,
            list_navigation,
            result_marks,
            (result_anchor, s.hits, s.hit, s.result_summary, s.result_query,
             s.highlights, s.occurrences, s.occurrence_position,
             opened_search_results, opened_bookmark),
            lexical_panel,
            comparison,
        )

    def restore_view(view):
        nonlocal mode, items, idx, offset, preferred_word, msg
        nonlocal buf, preview_summary, completion_idx, completion_options
        nonlocal history_pos, history_choices, prompt_origin, history_current
        nonlocal study_terms, study_anchor, parent_study, citation_summary
        nonlocal study_top, study_row, study_word, study_navigation
        nonlocal list_mode, list_items, list_navigation, result_marks, result_anchor
        nonlocal opened_search_results, opened_bookmark, lexical_panel, comparison
        (
            mode, items, idx, offset, preferred_word, s.anchor, msg,
            prompt, study_state, study_navigation, list_navigation,
            result_marks, results, lexical_panel, comparison,
        ) = view.copy()
        (
            buf, preview_summary, completion_idx, completion_options, history_pos,
            history_choices, prompt_origin, history_current,
        ) = prompt
        (
            study_terms, study_anchor, parent_study, citation_summary,
            study_top, study_row, study_word,
        ) = study_state
        (
            result_anchor, s.hits, s.hit, s.result_summary, s.result_query,
            s.highlights, s.occurrences, s.occurrence_position,
            opened_search_results, opened_bookmark,
        ) = results
        list_mode, list_items = mode, HELP if mode == "HELP" else items

    def traverse_history(back):
        nonlocal mode, offset, preferred_word, pending, count, msg, lexical_panel, comparison
        if not (s.back if back else s.forward):
            msg = f"No {'earlier' if back else 'later'} jump"
            if lexical_panel is not None:
                lexical_panel = replace(
                    lexical_panel, location=lexical_panel.location._replace(notice=msg)
                )
            return
        previous = s.versions, s.k
        target = s.history(back, capture_view().copy())
        pending = count = ""
        if target is None:
            mode, offset, preferred_word, msg, lexical_panel = "NORMAL", 0, None, "", None
            comparison = None
        else:
            restore_view(target)
        if previous != (s.versions, s.k):
            s.undo_locations.append(previous)
            s.redo_locations.clear()

    def record_action(origin, previous, timestamp, previous_jump):
        if s.back and s.back[-1] is not previous_jump:
            s.back[-1] = (*s.back[-1][:3], ViewJump(origin.copy(), False))
            return
        changed_panel = origin.mode != mode and (
            origin.mode in READER_PANELS or mode in READER_PANELS or origin.mode == "LEX"
        ) and {origin.mode, mode} != {"NOTES", "NOTE FILTER"}
        replaced_results = origin.mode == mode == "RESULTS" and items is not origin.items
        if changed_panel or replaced_results:
            s.remember_jump((*previous, timestamp, ViewJump(origin.copy(), True)))

    def checkpoint_lexical(location):
        nonlocal lexical_panel
        previous = lexical_panel.location
        if previous is None or (location.mode, location.selected) != (
            previous.mode, previous.selected
        ):
            origin = lexical_panel.origin if previous is None else capture_view().copy()
            s.remember_jump((s.versions, s.k, s.visited_at, ViewJump(origin, True)))
        lexical_panel = replace(lexical_panel, location=location)

    def browse_lexical():
        nonlocal mode, offset, opened_bookmark, msg
        from lexpane import show

        panel = lexical_panel
        try:
            target = show(
                win, s.db, panel.k, panel.aligned, version=s.versions[0],
                available=s.keys, scope=s.scope, set_scope=s.set_scope, palette=palette,
                resume=panel.resume, resume_position=panel.resume_position,
                preview=s.occurrence_preview, location=panel.location,
                checkpoint=checkpoint_lexical,
            )
        except (ValueError, OSError) as error:
            restore_view(panel.origin)
            msg = str(error)
            return
        if isinstance(target, JumpHistory):
            traverse_history(target.back)
            return
        origin = capture_view().copy()
        previous = s.versions, s.k
        timestamp = s.visited_at
        previous_jump = s.back[-1] if s.back else None
        restore_view(panel.origin)
        msg = ""
        if target is not None:
            try:
                s.accept_occurrence(target)
            except (ValueError, OSError) as error:
                msg = str(error)
            else:
                opened_bookmark = None
                mode, offset = "NORMAL", 0
        record_action(origin, previous, timestamp, previous_jump)
        if previous != (s.versions, s.k):
            s.undo_locations.append(previous)
            s.redo_locations.clear()

    def resume_session(name):
        nonlocal mode, offset, preferred_word, opened_search_results, opened_bookmark, msg
        saved_display = s.open_session(name)
        if isinstance(saved_display, dict):
            restored = {key: value for key, value in saved_display.items()
                        if key in display and type(value) is bool}
            with s.db:
                s.db.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)",
                                 (("display:" + key, str(int(value))) for key, value in restored.items()))
            display.update(restored)
        opened_bookmark = None
        opened_search_results = s.hits if s.result_query is not None and s.hits else None
        mode, offset, preferred_word = "NORMAL", 0, None
        msg = f"Study session: {name}"

    def restore_prompt_origin():
        nonlocal prompt_origin
        origin = prompt_origin
        restore_view(origin)
        prompt_origin = origin

    def verses_to_save():
        if prompt_origin and prompt_origin.mode == "RESULTS":
            index = prompt_origin.index
            anchor = prompt_origin.results[0]
            indices = set(prompt_origin.marks)
            if anchor is not None:
                first, last = sorted((anchor, index))
                indices.update(range(first, last + 1))
            if not prompt_origin.items:
                return []
            return [prompt_origin.items[i][:2] for i in sorted(indices or {index})]
        anchor = prompt_origin.anchor if prompt_origin else None
        return [
            (k, version) for k, version, text in s.selected_rows(anchor)
            if text != "[missing]" or next(passage(s.db, version, (k, k)), None) is not None
        ]

    while True:
        if worker and worker.future:
            if mode != "SEARCH" or preview_request != (buf, s.versions, s.scope, s.sort):
                worker.cancel()
            elif worker.future.done():
                finish_preview()
        if mode == "LEX":
            try:
                browse_lexical()
            except QuitReader:
                return
            continue
        if mode == "VISUAL" and s.anchor is None:
            mode = "NORMAL"
        word = None
        if preferred_word is not None and mode == "NORMAL":
            row = next(passage(s.db, s.versions[0], (s.k, s.k)), None)
            if row:
                tokens = row[1].split()
                word = min(preferred_word, len(tokens) - 1)
        height, width = win.getmaxyx()
        win.erase()

        def put(y, line, attr=0, height=height, width=width):
            if 0 <= y < height:
                try:
                    if isinstance(line, Heading):
                        attr |= palette.heading
                    win.addnstr(y, 0, line, max(0, width - 1), palette.row(attr))
                    number_length = getattr(line, "bookmark_number", 0)
                    if number_length:
                        win.addnstr(
                            y, 0, line[:number_length], min(number_length, width - 1),
                            palette.row(attr | curses.A_UNDERLINE),
                        )
                    match_attr, word_attr = palette.match, palette.word
                    for start, end in getattr(line, "spans", ()):
                        x = cell_width(line[:start])
                        match = line[start:end]
                        overlay = (
                            match_attr
                            if match_attr & curses.A_COLOR
                            else palette.row(attr | match_attr)
                        )
                        win.addnstr(y, x, match, len(match), overlay)
                    for start, end in getattr(line, "selected", ()):
                        selection = (
                            word_attr
                            if word_attr & curses.A_COLOR
                            else palette.row(word_attr | (attr ^ curses.A_REVERSE))
                        )
                        win.addnstr(
                            y,
                            cell_width(line[:start]),
                            line[start:end],
                            end - start,
                            selection,
                        )
                        for a, b in line.spans:
                            lo, hi = max(a, start), min(b, end)
                            if lo < hi:
                                win.addnstr(
                                    y,
                                    cell_width(line[:lo]),
                                    line[lo:hi],
                                    hi - lo,
                                    selection | curses.A_UNDERLINE,
                                )
                except curses.error:
                    pass

        detail = ""
        panel_name = "NOTES" if mode == "NOTE FILTER" else mode
        if mode == "SEARCH" and worker and worker.future:
            detail = "  Searching…"
        elif mode == "SEARCH" and preview_summary is not None:
            detail = f"  {preview_summary}"
        elif mode == "RESULTS":
            detail = f"  {citation_summary or s.result_summary}"
        elif mode == "VERSE LIST":
            detail = f"  {buf}"
        elif mode == "NOTES" and buf:
            detail = f"  /{buf}"
        put(
            0,
            f"{'NORMAL · RESULTS' if mode == 'RESULTS' else panel_name}{detail}  {label(s.k)}  {' / '.join(s.versions)}",
            palette.status or curses.A_REVERSE,
        )
        visible = 0
        y = 1
        page_rows = max(1, height - 2)
        preview = None
        if mode != "RESULTS" or list_mode != mode or items is not list_items:
            result_anchor = None
            result_marks.clear()
        selection = (
            range(min(result_anchor, idx), max(result_anchor, idx) + 1)
            if result_anchor is not None
            else range(0)
        )
        if mode == "COMPARE":
            line_width = max(1, width - 1)
            per_page = max(1, column_capacity(line_width) - 1)
            rows = comparison.rows
            last_page = (len(rows) - 2) // per_page
            idx = min(idx, last_page)
            start = 1 + idx * per_page
            lines = list(columns([rows[0], *rows[start:start + per_page]], line_width))
            max_offset = max(0, len(lines) - page_rows)
            offset = min(offset, max_offset)
            for y, line in enumerate(lines[offset:offset + page_rows], 1):
                put(y, line)
        elif mode == "STUDY":
            study_rows, study_words, note_starts = study_layout(
                tuple(items), max(1, width - 2)
            )
            study_row = min(study_row, max(0, len(study_rows) - 1))
            if study_rows:
                idx = study_rows[study_row][0]
            if study_word is not None and (
                study_word >= len(study_words) or study_words[study_word][0] != study_row
            ):
                study_word = None
            page = max(1, height - 2)
            study_top = min(study_top, study_row, max(0, len(study_rows) - page))
            study_top = max(study_top, study_row - page + 1)
            for row, (_, line) in enumerate(
                study_rows[study_top : study_top + page], study_top
            ):
                if study_word is not None and row == study_row:
                    _, left, right = study_words[study_word]
                    line = styled.MatchedText(line, (), [(left, right)])
                put(y, line, curses.A_REVERSE if row == study_row else 0)
                y += 1
        elif mode in READER_PANELS or mode == "SEARCH":
            lines = HELP if mode == "HELP" else items
            if mode != list_mode or lines is not list_items:
                list_navigation = ListNavigation()
                list_mode, list_items = mode, lines
            line_width = max(1, width - 2)
            if mode in ("SEARCH", "RESULTS"):
                if mode == "RESULTS" and citation_summary is not None and items and height >= 6:
                    page_rows //= 2
                    k, version, _ = items[idx]
                    versions = (version, *(v for v in s.versions if v != version))
                    body = "\n\n".join(
                        f"[{v}] {text}" for v, text in s.rows(versions, k)
                        if text != "[missing]" or v == version
                    )
                    preview = preview_lines(label(k), body, line_width)
                for y, (line, attr) in enumerate(
                    search_result_lines(
                        lines,
                        idx,
                        page_rows,
                        line_width,
                        result_marks if mode == "RESULTS" else None,
                        selection,
                    ),
                    1,
                ):
                    put(y, line, attr)
            elif mode in ("BOOKMARKS", "VERSIONS", "HISTORY"):
                page = max(1, height - 2)
                start = max(0, min(idx - page // 2, len(lines) - page))
                for i in range(start, min(start + page, len(lines))):
                    if mode == "BOOKMARKS":
                        k, version, added_at = lines[i]
                        stamp = added_at[:19].replace("T", " ")
                        line = f"{label(k)} [{version}]  {stamp} UTC"
                    elif mode == "VERSIONS":
                        version = lines[i]
                        line = version + (" (active)" if version in s.versions else "")
                    else:
                        versions, k, stamp = lines[i][:3]
                        line = f"{label(k)} [{' / '.join(versions)}]"
                        if i == history_current:
                            line += " (current)"
                        line += f"  {navigation_time(stamp)}"
                    put(i - start + 1, line, curses.A_REVERSE if i == idx else 0)
                if mode == "BOOKMARKS" and not lines:
                    put(1, "No bookmarks yet. Press m on a verse to add one.")
            elif mode in WORKSPACE_PANELS:
                if panel_name == "NOTES":
                    phrase = " ".join(buf.casefold().split())
                    lines = [note for note in items if not phrase or note.matches(phrase)]
                    if lines and height >= 6:
                        page_rows //= 2
                        preview = preview_lines(lines[idx].reference, lines[idx].body, line_width)
                start = max(0, min(idx - page_rows // 2, len(lines) - page_rows))
                for i in range(start, min(start + page_rows, len(lines))):
                    if panel_name == "NOTES":
                        line = f"{lines[i].reference}  {' '.join(lines[i].body.split())}"
                    elif mode == "VERSE LIST":
                        k, version = lines[i]
                        (_, text), = s.rows((version,), k)
                        line = f"{label(k)} [{version}]  {text}"
                    else:
                        line = lines[i]
                    put(i - start + 1, line, curses.A_REVERSE if i == idx else 0)
                if not lines:
                    put(1, {
                        "NOTES": "No matching personal notes. Use :note at a verse to write one.",
                        "NOTE FILTER": "No matching personal notes",
                        "LISTS": "No saved verse lists",
                        "VERSE LIST": "This verse list is empty",
                        "SESSIONS": "No saved study sessions",
                    }[mode])
            else:
                start = max(0, idx - max(0, (height - 3) // 2)) if mode == "THEME" else idx
                for i in range(start, len(lines)):
                    item = lines[i]
                    if mode == "HELP":
                        wrapped_lines = help_lines(item, line_width)
                        attr = curses.A_BOLD if isinstance(item, Heading) else 0
                    else:
                        wrapped_lines = display_wrap(item, line_width)
                        attr = curses.A_REVERSE if i == idx else 0
                    for part in wrapped_lines:
                        if y >= height - 1:
                            break
                        put(y, part, attr)
                        y += 1
                    if y >= height - 1:
                        break
        else:
            list_mode, list_items = None, None

            def render(i):
                k = s.keys[i]
                return verse_lines(
                    s,
                    i,
                    width=width,
                    numbers=display["numbers"],
                    changes=display["changes"],
                    headings=display["headings"],
                    parallel=display["parallel"],
                    expanded=display["expanded"],
                    word=word if mode == "NORMAL" else None,
                    bookmarked=any((v, k) in bookmark_locations for v in s.versions),
                    has_note=any(has_personal_note(v, k) for v in s.versions),
                )

            visible, current_lines = draw_passage(s, put, height, offset, render)
        if preview is not None:
            title = next(preview)
            available = height - page_rows - 3
            rows = list(preview)
            offset = min(offset, max(0, len(rows) - available))
            put(page_rows + 1, title, curses.A_BOLD)
            for y, line in enumerate(rows[offset:offset + available], page_rows + 2):
                put(y, line)
        if word is not None and mode == "NORMAL" and not msg:
            msg = f"Word {word + 1}: {tokens[word]}   Enter lookup"
        prompt = {"SEARCH": "/", "COMMAND": ":", "NOTE FILTER": "/"}.get(mode)
        default_footer = (
            STUDY_KEYS if mode == "STUDY" else pending + count or "? help  : jump  / search"
        )
        if mode == "HISTORY":
            default_footer = "j/k move  Enter jump  Esc close  Q quit"
        if mode == "VERSIONS":
            default_footer = "j/k move  Enter switch  Esc close"
        if mode == "COMPARE":
            default_footer = "Esc close"
            if last_page:
                default_footer += f"  h/l page {idx + 1}/{last_page + 1}"
            if max_offset:
                default_footer += "  j/k scroll"
        if mode == "BOOKMARKS":
            default_footer = "j/k move  Enter open  Esc close"
        if mode == "NOTES":
            default_footer = "j/k move  / find  J/K preview  Enter jump  Esc close"
        if mode in ("LISTS", "SESSIONS"):
            default_footer = "j/k move  Enter open  Esc close"
        if mode == "VERSE LIST":
            default_footer = "j/k move  J/K reorder  d remove  Enter jump  Esc close"
        if mode == "RESULTS":
            default_footer = "j/k move  v range  Space mark  y copy  :list add  Enter open"
            if citation_summary is not None:
                default_footer = "/ or Esc back to note  j/k choose  J/K preview  Enter open"
            elif s.result_query is not None:
                default_footer += "  Esc edit search"
        ghost = ""
        if mode == "COMMAND" and completion_options:
            suggestion = completion_options[completion_idx]
            if suggestion.casefold().startswith(buf.casefold()):
                ghost = suggestion[len(buf):].rstrip()
        footer = (
            "[ / ] sections  j/k scroll  Esc close  Q quit"
            if mode == "HELP"
            else (
                prompt + buf + ghost + "  " + msg
                if prompt
                else msg or default_footer
            )
        )
        put(height - 1, footer, curses.A_BOLD | palette.footer)
        if ghost:
            x = cell_width(prompt + buf)
            if x < width - 1:
                try:
                    win.addnstr(height - 1, x, ghost, width - 1 - x, palette.row(curses.A_DIM | palette.footer))
                except curses.error:
                    pass
        win.refresh()
        if worker and worker.future:
            win.timeout(30)
            try:
                key = win.get_wch()
            except curses.error:
                continue
            finally:
                win.timeout(-1)
        else:
            key = win.get_wch()
        if isinstance(key, int):
            key = curses.keyname(key).decode()
        if key == "Q" and mode not in ("COMMAND", "SEARCH", "NOTE FILTER"):
            return
        if key == "KEY_RESIZE":
            continue
        if key == "\x0f" or (
            key == "\t" and mode != "NOTE FILTER" and not (mode == "COMMAND" and completion_options)
        ):
            traverse_history(key == "\x0f")
            continue
        if mode == "SEARCH" and worker and worker.future and key in (*ENTER, "\x06", "\x02"):
            finish_preview()
            if preview_hits is None:
                continue
        previous_view = capture_view()
        previous_jump = s.back[-1] if s.back else None
        msg = ""
        previous_location = s.versions, s.k
        previous_timestamp = s.visited_at
        try:
            if mode == "COMPARE":
                if key in ("\x1b", "q", "c"):
                    restore_view(comparison.origin)
                elif key in ("h", "KEY_LEFT", "l", "KEY_RIGHT"):
                    step = -1 if key in ("h", "KEY_LEFT") else 1
                    page = max(0, min(last_page, idx + step))
                    if idx != page:
                        idx, offset = page, 0
                elif key in ("j", "KEY_DOWN", "k", "KEY_UP"):
                    step = 1 if key in ("j", "KEY_DOWN") else -1
                    offset = max(0, min(max_offset, offset + step))
                continue
            if mode == "NOTE FILTER":
                if key in (*ENTER, "\x1b"):
                    mode = "NOTES"
                    continue
                if key == "\x15":
                    buf = ""
                elif key == "\x17":
                    buf = re.sub(r"\S+$", "", buf.rstrip())
                elif key in ("KEY_BACKSPACE", "\x7f", "\b"):
                    buf = buf[:-1]
                elif len(key) == 1 and key.isprintable():
                    buf += key
                idx, offset = 0, 0
                continue
            if mode == "RESULTS" and key == ":":
                mode, buf = "COMMAND", ""
                completion_idx, completion_options = 0, []
                history_pos, history_choices = 0, []
                continue
            verse_motion = key in (
                "j",
                "k",
                "KEY_DOWN",
                "KEY_UP",
                "h",
                "l",
                "[",
                "]",
                "g",
                "G",
                "\x04",
                "\x15",
                "\x06",
                "\x02",
                "\x0f",
                "\t",
                "u",
                "\x12",
                "n",
                "N",
            )
            if mode == "NORMAL" and not (
                verse_motion or key.isdecimal() or key in ("w", "b", "L", "e", "m", " ", *ENTER)
            ):
                preferred_word = None
            if (mode == "RESULTS" and citation_summary is None and key == "\x1b"
                and (result_marks or selection)):
                result_anchor = None
                result_marks.clear()
                continue
            if (
                mode == "RESULTS"
                and citation_summary is None
                and s.result_query is not None
                and key in ("q", "/", "\x1b")
            ):
                mode, buf = "SEARCH", s.result_query
                items = s.hits[:SEARCH_PREVIEW_LIMIT]
                idx = min(idx, len(items) - 1)
                preview_summary = s.result_summary
                history_pos, history_choices = 0, []
                continue
            if mode == "RESULTS" and parent_study and (
                key == "\x1b" or (key == "/" and citation_summary is not None)
            ):
                items, study_terms, idx = parent_study
                parent_study, mode = None, "STUDY"
                citation_summary = None
                offset = 0
                msg = STUDY_KEYS
                continue
            if key == "\x1b":
                if mode == "COMMAND" and prompt_origin and prompt_origin.mode == "RESULTS":
                    restore_prompt_origin()
                    continue
                preferred_word = None
                mode, buf, count, pending = "NORMAL", "", "", ""
                s.anchor = None
                continue
            if (
                mode in READER_PANELS
                or mode == "SEARCH"
                and key in ("\x06", "\x02", *ENTER)
            ):
                size = len(items) if mode in ("STUDY", "SEARCH") else len(lines)
                if mode == "HELP" and key in ("[", "]"):
                    if key == "]":
                        section = min(
                            len(HELP_STARTS) - 1, bisect_left(HELP_STARTS, idx + 1)
                        )
                    else:
                        section = max(0, bisect_left(HELP_STARTS, idx) - 1)
                    idx = HELP_STARTS[section]
                    continue
                if mode == "STUDY":
                    if key in ("w", "b") and study_words:
                        count_words = int(study_navigation.count or 1)
                        study_navigation.count = ""
                        study_navigation.pending_g = False
                        if study_word is None:
                            if key == "w":
                                target = bisect_left(study_words, (study_row,)) + count_words - 1
                            else:
                                target = bisect_left(study_words, (study_row + 1,)) - count_words
                        else:
                            target = study_word + (count_words if key == "w" else -count_words)
                        study_word = max(0, min(len(study_words) - 1, target))
                        study_row = study_words[study_word][0]
                        continue
                    if study_anchor is not None and key in ("[", "]"):
                        forward = key == "]"
                        count_notes = int(study_navigation.count or 1)
                        remaining = (len(note_starts) - idx - 1 if forward else idx) if items else 0
                        if count_notes > remaining:
                            target = study.adjacent_note(
                                s.db, s.versions[0], study_anchor, forward, count_notes - remaining
                            )
                            if target is not None:
                                k, index = target
                                s.jump(s.versions, k)
                                study_anchor = k
                                items, study_terms = verse_annotations()
                                starts = study_layout(tuple(items), max(1, width - 2))[2]
                                study_row = starts[index]
                                study_word, study_top = None, study_row
                                study_navigation = ListNavigation()
                                continue
                            msg = "Last annotated verse" if forward else "First annotated verse"
                    position = study_navigation.move(
                        key,
                        study_row,
                        len(study_rows),
                        height - 2,
                        section_starts=note_starts,
                    )
                    if position is not None:
                        if position != study_row:
                            study_row, study_word = position, None
                        continue
                elif mode != "SEARCH":
                    position = list_navigation.move(key, idx, size, page_rows)
                    if position is not None:
                        if position != idx and (mode == "NOTES" or citation_summary is not None):
                            offset = 0
                        idx = position
                        continue
                if mode == "NOTES" and key == "/":
                    mode = "NOTE FILTER"
                elif key in ("J", "K") and (
                    mode == "NOTES" or mode == "RESULTS" and citation_summary is not None
                ):
                    offset = max(0, offset + (1 if key == "J" else -1))
                elif mode == "VERSE LIST" and items and key in ("J", "K", "d"):
                    items, idx = study_workspace.change_verse_list(
                        s.db, buf, items[idx], {"J": 1, "K": -1, "d": 0}[key]
                    )
                elif mode in WORKSPACE_PANELS and key in ENTER and lines:
                    if mode == "LISTS":
                        buf = items[idx]
                        items, idx, mode = study_workspace.verse_list(s.db, buf), 0, "VERSE LIST"
                    elif mode == "SESSIONS":
                        resume_session(items[idx])
                    else:
                        k, version = lines[idx][:2]
                        s.jump([version], k)
                        opened_bookmark = None
                        mode, offset = "NORMAL", 0
                elif mode == "SEARCH" and key in ("\x06", "\x02"):
                    idx = max(
                        0,
                        min(size - 1, idx + (1 if key == "\x06" else -1)),
                    )
                elif key in ENTER and mode == "SEARCH" and items:
                    request = (buf, s.versions, s.scope, s.sort)
                    hits = preview_hits if preview_hits is not None and preview_request == request else s.find(buf)
                    s.remember_search(buf)
                    if hits:
                        s.set_hits(hits, query=buf)
                        items, idx, mode = hits, min(idx, len(hits) - 1), "RESULTS"
                    else:
                        items, idx, preview_summary = [], 0, str(SearchCounts(0, 0))
                        msg = "No matching verses"
                elif key in ENTER and mode == "RESULTS" and items:
                    if citation_summary is not None:
                        s.set_hits(items, text_search=True)
                        citation_summary = None
                    s.accept(idx)
                    opened_bookmark = None
                    opened_search_results = s.hits if s.result_query is not None else None
                    msg = s.result_summary
                    mode, offset = "NORMAL", 0
                elif key == "v" and mode == "RESULTS" and items:
                    result_anchor = idx if result_anchor is None else None
                elif key == " " and mode == "RESULTS" and items:
                    if selection:
                        result_marks.update(selection)
                        result_anchor = None
                    else:
                        result_marks.symmetric_difference_update((idx,))
                elif key == "y" and mode == "RESULTS" and items:
                    selected = sorted(result_marks.union(selection)) or (idx,)
                    text = "\n".join(
                        f"{label(k)} [{version}] {body}"
                        for k, version, body in (items[index] for index in selected)
                    )
                    copy_to_clipboard(text)
                    result_anchor = None
                    result_marks.clear()
                    msg = "Copied 1 result" if len(selected) == 1 else f"Copied {len(selected)} results"
                elif key == "e" and mode == "RESULTS" and items:
                    k, version, _ = items[idx]
                    _, text = s.rows((version,), k)[0]
                    msg = edit_in_vim(win, s.db, f"{label(k)} [{version}] {text}")
                elif key in ENTER and mode == "BOOKMARKS" and items:
                    k, version, added_at = items[idx]
                    s.jump([version], k)
                    opened_bookmark = (added_at, version, k)
                    mode, offset = "NORMAL", 0
                elif key in ENTER and mode == "HISTORY":
                    versions, k, _ = items[idx]
                    s.jump(versions, k)
                    mode, offset = "NORMAL", 0
                elif key in ENTER and mode == "VERSIONS":
                    s.jump([items[idx]], s.k)
                    mode, offset = "NORMAL", 0
                elif key in ENTER and mode == "THEME":
                    theme_name = tuple(themes.OPTIONS)[idx]
                    replacement = themes.styles(theme_name)
                    if palette.background or replacement.background:
                        win.bkgd(" ", replacement.background)
                    palette = replacement
                    with s.db:
                        s.db.execute(
                            "INSERT OR REPLACE INTO settings VALUES('theme',?)",
                            (theme_name,),
                        )
                    mode, msg = "NORMAL", f"Theme: {theme_name}"
                elif key in ENTER and mode == "SEARCH" and preview_summary is not None:
                    s.remember_search(buf)
                    msg = "No matching verses"
                elif key == "/" and mode == "STUDY":
                    query = note_reference_query(items[idx], study_anchor) if items else ""
                    if not query:
                        msg = "No Scripture references in this note"
                        continue
                    hits = search(s.db, s.versions, query)
                    if not hits:
                        msg = "No cited verses available in the current editions"
                        continue
                    parent_study = items, study_terms, idx
                    citation_summary = str(SearchCounts.from_highlights(hits))
                    items, idx, offset, mode = hits, 0, 0, "RESULTS"
                elif key in ENTER and mode == "STUDY" and items:
                    if (
                        isinstance(study_terms[idx], dict)
                        and "alignment" in study_terms[idx]
                    ):
                        lexical_panel = LexicalPanel(
                            s.k, previous_view.copy(),
                            aligned=study_terms[idx]["alignment"],
                        )
                        mode = "LEX"
                        continue
                    if study_terms[idx] is None:
                        msg = items[idx]
                        continue
                    selected = study_terms[idx]
                    if isinstance(selected, dict):
                        hits = s.linked_verses(selected["strong"], original=True)
                    else:
                        term, res = selected
                        hits = s.linked_verses(term, res)
                    if study_anchor is not None:
                        if not hits:
                            msg = "No linked verses in the current scope"
                            continue
                        if len(hits) == 1 and hits[0][0] == study_anchor:
                            msg = "This entry links only to the current verse"
                            continue
                    parent_study = items, study_terms, idx
                    s.set_hits(hits)
                    items, idx, mode = hits, 0, "RESULTS"
                    msg = f"{len(hits)} linked verses"
                elif key in ("q", "?") or key in ENTER and mode in ("HELP", "STUDY"):
                    citation_summary = None
                    mode = "NORMAL"
                continue
            if mode in ("COMMAND", "SEARCH"):
                if key in ("\x06", "\x02") and mode == "COMMAND":
                    if completion_options:
                        completion_idx = (
                            completion_idx + (1 if key == "\x06" else -1)
                        ) % len(completion_options)
                        option = completion_options[completion_idx]
                        if not option.casefold().startswith(buf.casefold()):
                            msg = option + "  Tab completes"
                    continue
                key = {"KEY_UP": "\x10", "KEY_DOWN": "\x0e"}.get(key, key)
                if key in ("\x10", "\x0e"):
                    if not history_choices:
                        setting = (
                            "search_history" if mode == "SEARCH" else "command_history"
                        )
                        history_choices = [
                            buf,
                            *(
                                text
                                for text in s.prompt_history(setting)
                                if text != buf
                            ),
                        ]
                    history_pos = max(
                        0,
                        min(
                            len(history_choices) - 1,
                            history_pos + (1 if key == "\x10" else -1),
                        ),
                    )
                    buf = history_choices[history_pos]
                elif key in ENTER:
                    if ghost:
                        buf = completion_options[completion_idx]
                        completion_options = []
                    submitted = buf.strip()
                    history_pos, history_choices = 0, []
                    if submitted:
                        s.remember_prompt("command_history", submitted)
                    cmd, _, arg = submitted.partition(" ")
                    if cmd == "help" and not arg:
                        mode, idx = "HELP", 0
                        continue
                    if cmd in ("his", "hist", "history") and not arg:
                        forward = s.verse_jumps(s.forward)
                        items = [*forward, (s.versions, s.k, s.visited_at), *reversed(s.verse_jumps(s.back))]
                        mode, idx = "HISTORY", len(forward)
                        history_current = idx
                        continue
                    if cmd in ("versions", "v") and not arg:
                        items = [
                            name for (name,) in s.db.execute(
                                "SELECT name FROM editions ORDER BY name"
                            )
                        ]
                        mode, idx = "VERSIONS", items.index(s.versions[0])
                        continue
                    if cmd in ("versions", "v", "use"):
                        vs = [edition(s.db, v.strip()) for v in arg.split(",")]
                        s.jump(vs, s.k)
                    elif cmd == "note":
                        if arg:
                            raise ValueError(":note edits the current verse’s personal note")
                        msg = edit_personal_note()
                    elif cmd == "notes":
                        scope = scope_reference(arg, s.k)
                        items = study_workspace.personal_notes(s.db, library_path, scope)
                        mode, idx, offset, buf = "NOTES", 0, 0, ""
                        continue
                    elif cmd == "list":
                        action, _, name = arg.strip().partition(" ")
                        name = name.strip()
                        if action == "add" and name:
                            added = study_workspace.append_verses(s.db, name, verses_to_save())
                            if prompt_origin and prompt_origin.mode in ("VISUAL", "RESULTS"):
                                restore_prompt_origin()
                            else:
                                mode, offset = "NORMAL", 0
                            msg = f"Added {added} to {name}"
                            continue
                        if action == "export" and name:
                            name, separator, target = name.partition(" > ")
                            text = study_workspace.list_markdown(s.db, name.strip())
                            if separator:
                                path = Path(target.strip()).expanduser()
                                with path.open("x", encoding="utf-8") as output:
                                    output.write(text)
                                msg = f"Exported {path}"
                            else:
                                copy_to_clipboard(text)
                                msg = f"Copied {name} as Markdown"
                        elif not action:
                            items = study_workspace.named_entries(s.db, "verse-list")
                            mode, idx, offset = "LISTS", 0, 0
                            continue
                        else:
                            buf = name if action == "open" and name else arg.strip()
                            items, idx, offset, mode = (
                                study_workspace.verse_list(s.db, buf), 0, 0, "VERSE LIST"
                            )
                            continue
                    elif cmd == "session":
                        action, _, name = arg.strip().partition(" ")
                        name = name.strip()
                        if action == "save" and name:
                            s.save_session(name, s.result_query, display)
                            if prompt_origin and prompt_origin.mode == "RESULTS":
                                restore_prompt_origin()
                            else:
                                mode, offset = "NORMAL", 0
                            msg = f"Saved study session: {name}"
                        elif action:
                            resume_session(name if action == "open" and name else arg.strip())
                        else:
                            items = study_workspace.named_entries(s.db, "session")
                            mode, idx, offset = "SESSIONS", 0, 0
                        continue
                    elif cmd in ("import", "export") and not arg:
                        curses.def_prog_mode()
                        curses.endwin()
                        try:
                            bundles.menu(s.db, cmd)
                            input("Press Enter to return to the reader. ")
                        except (EOFError, KeyboardInterrupt):
                            pass
                        finally:
                            curses.reset_prog_mode()
                            win.clearok(True)
                        bookmark_rows = bookmarks(s.db)
                        bookmark_locations = {(version, k) for k, version, _ in bookmark_rows}
                        has_personal_note.cache_clear()
                    elif cmd == "rec":
                        import webbrowser
                        from urllib.parse import quote

                        if arg:
                            raise ValueError(":rec opens the current verse")
                        reference = label(s.k)
                        if open_recovery_app(s.k, recovery_app_verse):
                            recovery_app_verse = s.k
                            msg = f"Holy Bible · {reference}"
                        else:
                            # The verse requester treats a bare query as its initial reference.
                            url = "https://text.recoveryversion.bible/list/?" + quote(reference)
                            try:
                                opened = webbrowser.open_new_tab(url)
                            except webbrowser.Error as error:
                                raise ValueError(str(error)) from error
                            if not opened:
                                raise ValueError(f"Could not open browser: {url}")
                            msg = f"Recovery Version · {reference}"
                    elif cmd == "show":
                        import webbrowser
                        from urllib.parse import urlencode

                        if arg:
                            raise ValueError(":show opens the current verse")
                        reference = label(s.k)
                        url = "https://acswebapps.com/apps/show-words/#" + urlencode(
                            {"ref": reference}
                        )
                        try:
                            opened = webbrowser.open_new_tab(url)
                        except webbrowser.Error as error:
                            raise ValueError(str(error)) from error
                        if not opened:
                            raise ValueError(f"Could not open browser: {url}")
                        try:
                            copy_to_clipboard(reference)
                        except (ValueError, OSError):
                            msg = f"Show Words · {reference}"
                        else:
                            msg = f"Show Words · copied {reference}"
                    elif cmd in BIBLE_HUB_SECTIONS:
                        import webbrowser

                        if arg.strip():
                            raise ValueError(f":{cmd} opens the current verse")
                        book, chapter, verse = parts(s.k)
                        slug = (
                            "songs"
                            if book == 22
                            else names[book].lower().replace(" ", "_")
                        )
                        section = BIBLE_HUB_SECTIONS[cmd]
                        url = f"https://biblehub.com/{section}/{slug}/{chapter}-{verse}.htm"
                        try:
                            if not webbrowser.open_new_tab(url):
                                msg = f"Could not open browser: {url}"
                        except webbrowser.Error as error:
                            msg = str(error)
                    elif cmd in ("scope", "sc"):
                        s.set_scope(arg)
                        msg = f"Search scope: {s.scope or 'all books'}"
                    elif cmd in ("theme", "th"):
                        items = [
                            f"{name} · {description}"
                            + (" (active)" if name == theme_name else "")
                            for name, description in themes.OPTIONS.items()
                        ]
                        mode, idx = "THEME", tuple(themes.OPTIONS).index(theme_name)
                        msg = "j/k choose  Enter apply  Esc cancel"
                        continue
                    elif cmd == "sort":
                        if arg not in ("exact", "relevance", "reference"):
                            raise ValueError(
                                "Use :sort exact, :sort relevance or :sort reference"
                            )
                        s.sort = arg
                        msg = f"Search order: {arg}"
                    elif cmd == "lookup":
                        study_anchor = None
                        entries = study.lookup(s.db, arg)
                        items = [" | ".join(row) for row in entries]
                        study_terms = [(arg, row[0]) for row in entries]
                        for entry in lexical.definitions(s.db, arg):
                            items.append(
                                f"{entry['strong']} · {entry['lemma']} [{entry['source']}] {entry['definition'] or entry['derivation']}"
                            )
                            study_terms.append({"strong": entry["strong"]})
                        mode, idx = "STUDY", 0
                        study_top, study_row, study_word = 0, 0, None
                        study_navigation = ListNavigation()
                        msg = STUDY_KEYS if items else "No study entries"
                        continue
                    elif cmd == "occ":
                        hits = s.linked_verses(arg)
                        s.set_hits(hits)
                        items, idx, mode = hits, 0, "RESULTS"
                        msg = f"{len(hits)} linked verses"
                        continue
                    else:
                        s.jump(s.versions, s.keys[s.resolve(buf)])
                    mode, offset = "NORMAL", 0
                elif key == "\x17":  # Ctrl-W
                    buf = re.sub(r"\S+$", "", buf.rstrip())
                elif key == "\x15":  # Ctrl-U
                    buf = ""
                elif key in ("KEY_BACKSPACE", "\x7f", "\b"):
                    buf = buf[:-1]
                elif key == "\t" and mode == "COMMAND":
                    if completion_options:
                        inline_options = [
                            i for i, option in enumerate(completion_options)
                            if option.casefold().startswith(buf.casefold())
                        ]
                        if len(inline_options) > 1 and completion_idx in inline_options:
                            next_option = inline_options.index(completion_idx) + 1
                            completion_idx = inline_options[next_option % len(inline_options)]
                            continue
                        buf = completion_options[completion_idx]
                elif len(key) == 1 and key.isprintable():
                    buf += key
                if key not in ("\x10", "\x0e"):
                    history_pos, history_choices = 0, []
                if mode == "SEARCH":
                    items, idx, preview_summary = [], 0, None
                    preview_hits = None
                    preview_request = (buf, s.versions, s.scope, s.sort)
                    if worker:
                        worker.cancel()
                    if buf.strip():
                        if worker:
                            worker.start(s.versions, buf, s.scope, s.sort)
                        else:
                            preview_hits, counts = matching_rows(s.db, s.versions, buf, s.scope, s.sort)
                            items = preview_hits[:SEARCH_PREVIEW_LIMIT]
                            preview_summary = str(counts)
                elif mode == "COMMAND":
                    completion_idx = 0
                    completion_options = completions(s, buf)
                    if completion_options:
                        if not completion_options[0].casefold().startswith(buf.casefold()):
                            msg = "  ".join(completion_options[:3])
                    elif buf:
                        try:
                            k = s.keys[s.resolve(buf)]
                            msg = label(k) + " " + s.rows(s.versions, k)[0][1]
                        except ValueError:
                            pass
                continue
            if pending:
                op, pending = pending, ""
                if op == "g" and key == "g":
                    s.jump(s.versions, s.keys[0])
                elif op == "'":
                    row = s.db.execute(
                        "SELECT version,k FROM marks WHERE name=?", (key,)
                    ).fetchone()
                    if row:
                        s.jump([row[0]], row[1])
                    else:
                        msg = "Unknown mark"
                offset = 0
                continue
            if len(key) == 1 and key.isascii() and key.isdigit():
                count = (count + key)[:6]
                continue
            n = int(count or 1)
            numbered, count = bool(count), ""
            if key not in ("J", "K", "L", "e", "m", " ", "u", "\x12"):
                offset = 0
            if key in ("g", "'"):
                pending = key
            elif key == "c" and mode == "NORMAL":
                rows = s.comparison_rows()
                if len(rows) < 2:
                    restore_view(previous_view)
                    msg = "Only one installed translation contains this verse"
                else:
                    comparison = VerseComparison(previous_view.copy(), rows)
                    mode, idx, offset = "COMPARE", 0, 0
            elif key == "M" and mode == "NORMAL":
                bookmark_rows = bookmarks(s.db)
                bookmark_locations = {(version, k) for k, version, _ in bookmark_rows}
                items, idx, mode = bookmark_rows, 0, "BOOKMARKS"
            elif key == " " and mode == "NORMAL":
                msg = edit_personal_note()
            elif key == "m" and mode == "NORMAL":
                for version in s.versions:
                    row = next(passage(s.db, version, (s.k, s.k)), None)
                    if row is not None:
                        break
                if row is None:
                    raise ValueError("Verse unavailable")
                added = toggle_bookmark(s.db, version, s.k)
                bookmark_rows = bookmarks(s.db)
                bookmark_locations = {(version, k) for k, version, _ in bookmark_rows}
                msg = "Bookmark added" if added else "Bookmark removed"
            elif key == "L" or (key == "o" and s.occurrences is not None):
                resume = s.occurrences if key == "o" else None
                lexical_panel = LexicalPanel(
                    s.hits[s.hit][0] if resume is not None else s.k,
                    previous_view.copy(),
                    resume=resume,
                    resume_position=s.occurrence_position,
                )
                mode = "LEX"
            elif key == "q":
                return
            elif key in ("J", "K"):
                offset = max(
                    0, min(current_lines - 1, offset + (n if key == "J" else -n))
                )
            elif key in ("j", "k", "KEY_DOWN", "KEY_UP", "h", "l", "]", "["):
                s.motion({"KEY_DOWN": "j", "KEY_UP": "k"}.get(key, key), n)
            elif key in ("\x04", "\x15", "\x06", "\x02"):
                s.motion(
                    "j" if key in ("\x04", "\x06") else "k",
                    n * max(1, visible // (2 if key in ("\x04", "\x15") else 1)),
                )
            elif key == "G":
                s.jump(
                    s.versions, s.keys[s.resolve(str(n))] if numbered else s.keys[-1]
                )
            elif key in ("u", "\x12"):
                undoing = key == "u"
                source, destination = (
                    (s.undo_locations, s.redo_locations)
                    if undoing
                    else (s.redo_locations, s.undo_locations)
                )
                if source:
                    for _ in range(min(n, len(source))):
                        destination.append((s.versions, s.k))
                        s.restore(source.pop())
                    s.visited_at = navigation_timestamp()
                    previous_location = None
                    offset = 0
                else:
                    msg = f"No location to {'undo' if undoing else 'redo'}"
            elif key == "R" or (
                key == "/"
                and opened_search_results is s.hits
                and s.k == s.hits[s.hit][0]
                and s.hits[s.hit][1] in s.versions
            ):
                s.anchor = None
                parent_study = None
                mode, items, idx = "RESULTS", s.hits, s.hit
                if s.result_query is None:
                    msg = "j/k preview  Enter open  Esc return"
            elif key in ("/", ":"):
                s.anchor = None
                parent_study = None
                completion_idx = 0
                completion_options = []
                preview_summary = None
                mode, buf, items, idx = (
                    ("SEARCH" if key == "/" else "COMMAND"),
                    "",
                    [],
                    0,
                )
                history_pos, history_choices = 0, []
            elif key == "?":
                s.anchor = None
                mode, idx = "HELP", 0
            elif key in ("n", "N") and opened_bookmark is not None:
                if not bookmark_rows:
                    msg = "No bookmarks"
                    continue
                ordered = [(stamp, version, k) for k, version, stamp in bookmark_rows]
                position = bisect_left(ordered, opened_bookmark)
                step = n if key == "n" else -n
                if step > 0 and (
                    position == len(ordered) or ordered[position] != opened_bookmark
                ):
                    position -= 1
                position = (position + step) % len(ordered)
                stamp, version, k = ordered[position]
                s.jump([version], k)
                opened_bookmark = stamp, version, k
                msg = f"Bookmark {position + 1}/{len(ordered)}"
            elif key in ("n", "N"):
                s.accept(s.hit + (n if key == "n" else -n))
                msg = (
                    f"{s.hit + 1}/{len(s.hits)} · o occurrences"
                    if s.occurrences is not None
                    else s.result_summary
                )
            elif key in ("|", "D", "H", "z", "#"):
                option = {"|": "parallel", "D": "changes", "H": "headings",
                          "z": "expanded", "#": "numbers"}[key]
                display[option] = not display[option]
                with s.db:
                    s.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",
                                 ("display:" + option, str(int(display[option]))))
            elif key == "V":
                if s.cycle_version():
                    mode = "NORMAL"
                else:
                    msg = "No other translation has this verse"
            elif key == "v":
                s.anchor = s.i if s.anchor is None else None
                mode = "VISUAL" if s.anchor is not None else "NORMAL"
            elif key == "e":
                msg = edit_in_vim(win, s.db, s.selected_text())
            elif key == "y":
                copy_to_clipboard(s.selected_text())
                s.anchor, mode, msg = None, "NORMAL", "Copied"
            elif key in ("w", "b"):
                row = next(passage(s.db, s.versions[0], (s.k, s.k)), None)
                if row:
                    last = len(row[1].split()) - 1
                    if word is None:
                        preferred_word = (
                            min(n - 1, last) if key == "w" else max(0, last - n + 1)
                        )
                    else:
                        preferred_word = max(
                            0, min(last, word + (n if key == "w" else -n))
                        )
            elif key in ENTER:
                study_anchor = s.k
                items, study_terms = verse_annotations(None if word is None else word + 1)
                if word is not None:
                    for mapping in lexical.aligned(s.db, s.versions[0], s.k, word + 1):
                        items.append(
                            f"Original token {mapping[1]} [{mapping[0]}] · alignment: {mapping[2]}"
                        )
                        study_terms.append({"alignment": mapping})
                    text = s.rows((s.versions[0],), s.k)[0][1]
                    for headword, reading in pronunciations.selected(s.db, text, label(s.k), word):
                        items.append(f"Pronunciation · {headword} · {reading}")
                        study_terms.append(None)
                preferred_word = None
                study_top, study_row, study_word = 0, 0, None
                study_navigation = ListNavigation()
                mode, idx, msg = (
                    "STUDY",
                    0,
                    STUDY_KEYS
                    if items
                    else "No linked annotations for this selection · Esc then L for source verse",
                )
        except QuitReader:
            return
        except (ValueError, OSError) as error:
            msg = str(error)
        finally:
            if mode in ("COMMAND", "SEARCH"):
                if previous_view.mode != mode:
                    prompt_origin = previous_view.copy()
            elif mode != "LEX":
                origin = prompt_origin if previous_view.mode in ("COMMAND", "SEARCH") else None
                prompt_origin = None
                record_action(
                    origin or previous_view, previous_location, previous_timestamp, previous_jump
                )
            if previous_location is not None and previous_location != (s.versions, s.k):
                if s.visited_at == previous_timestamp:
                    s.visited_at = navigation_timestamp()
                s.undo_locations.append(previous_location)
                s.redo_locations.clear()
