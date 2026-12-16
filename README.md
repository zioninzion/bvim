# bvim

An offline Bible reader for the terminal. Open a passage, follow indexed search hits, compare editions, and return to your original verse using one jump history.

## Quick start

![Terminal demo of cloning bvim, installing ASV, opening John 3:16–18, and searching for eternal life](docs/quickstart.gif)

### 1. Install bvim

Use Git and Python 3.9 or newer with curses and SQLite FTS5 on macOS or Linux. There are no Python package dependencies. Paste these commands into your terminal.

```sh
git clone https://github.com/zioninzion/bvim.git
cd bvim
export PATH="$PWD:$PATH"
```

If you already cloned the repo, run the `export` command from its directory. It adds `bvim` to the current shell's PATH. In a new terminal, return to the repo and run it again, or use `./bvim` from the repo directory.

### 2. Install a translation

```sh
bvim
```

On first launch, type `1` and press Enter to select ASV. Type `i` and press Enter to download and install it. When the menu returns, press Enter to open the reader. The installed translation is available offline.

### 3. Read and search

Move by verse with `j` and `k`, open help with `?`, or quit with `q`. Back at the shell, paste either command to open a passage or browse search hits.

```sh
bvim 'John 3:16-18'
```

```sh
bvim eternal life
```

In the reader, press `/`, type a query, and press Enter to focus the results. Press Enter again to open the selected verse. Use `n` and `N` for the next and previous hit, or Ctrl-O to jump back.

### More setup options

```sh
bvim setup
```

Choose a translation by number, or type its abbreviation or name to filter the list. Enter several numbers together, such as `1,5,6`, or an inclusive range like `1-11`, or build a selection across searches. Type `i` and press Enter to install the selected translations and study resources. Press `l` to select local verse-per-line files. Enter a path, a glob such as `*.txt`, or a regex such as `re:^(KJV|YLT)\.txt$`. Patterns match filenames in the current directory. A blank entry lists `.txt` files for selection by number or range. The filename stem becomes the translation ID, with spaces and other unsupported characters replaced by underscores.

The default menu offers ASV, WEB, BSB, KJV, Darby and YLT from a pinned [thiagobodruk/bible snapshot](https://github.com/thiagobodruk/bible/tree/4c8b8a4a7bd75fee381e1b55523b152191d6a1a5). Select **OSHB** for the pointed Hebrew and Aramaic text of the Westminster Leningrad Codex. After installation, open it with `bvim tui Genesis 1:1 -V OSHB`. Select **NESTLE1904** for Eberhard Nestle’s Greek New Testament. After installation, open it with `bvim tui John 1:1 -V NESTLE1904`. Catalog editions preserve their source verse numbering. Search by abbreviation or name to find other upstream editions, such as ESV or NIV, and import them from a local file. [Import formats and source details](docs/data.md)

### More ways to open the reader

| Run in a terminal | What opens |
|---|---|
| `bvim` | Resume the last reading location. |
| `bvim mat 3:5` | Open Matthew 3:5 in the reader. |
| `bvim mat 3:5-8` | Center Matthew 3:5 and select verses 5–8. Press `y` to copy the passage with references or Esc to clear the selection. |
| `bvim 'Mat 3:5; John 3:16'` | Browse those references in the supplied order. Press Enter to open the selected verse. |
| `bvim eternal life` | Browse text search results. Exact phrases rank ahead of separated terms. |

Open a shared ATLCS passage with a quoted link or fragment, for example `bvim '#bible/asv/42/3/16,18'`. Install the linked translation first. A consecutive selection opens as a range, and a disjoint selection opens with the shared verses marked for copying. Whole-chapter ranges such as `Matt. 3–4` and combined readings such as `2 John & Jude` also work.

Quote reference lists containing semicolons so the shell passes the whole list to bvim. The same quoting works for a shell variable:

```sh
passage='Jn 3:16, 18-21; Rom 8.1-2'
bvim "$passage"
```

For a short navigation exercise, run `bvim Jn 3:16`. Press `l` to reach John 4:1 and Ctrl-O to return. Press `m` to bookmark John 3:16. In a later session, press `M`, select the bookmark, and press Enter to return. Press `?` for the key reference and `q` to quit the reader.

Import a second local file under its own ID and enter `:versions ASV,KJV` to compare the same numeric reference. **|** switches between stacked and column layouts. **D** marks wording changes relative to the first edition. Missing verses are labeled individually. A matching numeric reference can correspond to different material across versifications.

## Take personal notes

With a verse selected in the reader, press Space or run `:note` to open its personal note in Vim. Press `i` to write, then Esc and `:wq` to save. When you return to the reader, an asterisk marks the saved note. Notes live in `~/.local/share/bvim/library.db.notes/` by default. A custom library uses a directory named after its database file with `.notes` appended. The `e` key saves editable copies in `edits/` beside the library.

Enter `:notes` to browse notes across installed translations or `:notes Romans` to limit the list to Romans. Press `/` to find a phrase, `J` / `K` to scroll the selected note’s preview, and Enter to jump to its verse.

## Look up pronunciations

With the ATLCS checkout beside bvim, install its local pronunciation dictionary once.

```sh
bvim pronunciations ../atlcs/public/assets/bible-pronunciations.json
```

Use `w` or `b` to select a word and press Enter. The Study panel shows available pronunciations alongside annotations. Selecting any word in a multiword name opens the same pronunciation. The dictionary stays in the active library for offline use.

## Read study notes

In the Study panel, press `]` or `[` to jump to the start of the next or previous note. At a verse boundary the reader continues to the next or previous annotated verse in the primary edition, skipping verses without notes. Counts work across verses, and Ctrl-O returns to the previous verse and note. Use `j` / `k` or the arrow keys to move through wrapped lines, `Ctrl-D` / `Ctrl-U` for half pages, and Page Down / Page Up for full pages. Use `gg` / `G` to jump to the start or end. Use `w` / `b` to highlight the next or previous word, including across lines. Prefix a motion with a count to repeat it. Enter opens the linked verses or original-language entry for the current line. When a note links only to the verse you’re reading, Enter keeps the note open. Press `/` to preview the current note’s Scripture references. Use `j` / `k` to select a citation and `J` / `K` to scroll its preview. Enter opens the verse. Press `/` again or Esc to return to the same spot in the note.

## Study a verse in Greek or Hebrew

Install the two tagged texts and their dictionaries once. Afterward, lexical study works offline, including from the CLI with no translation selected.

```sh
bvim data install macula-greek
bvim data install macula-hebrew
bvim data install strongs-greek
bvim data install strongs-hebrew
bvim lex John 1:1 --word 5
bvim lex Genesis 1:1 --format jsonl
bvim occurrences G3056 --in John --count
bvim morph N-NSM --in NT
```

In the reader, press **L** at a verse. Move with **j/k**, **w/b**, or **Up/Down**. **Home/End** go to the first or last row and **Page Up/Down** move a page. **Enter**, **l**, or **Right** opens a definition or the selected occurrence passage. Press **o** from the word list or a definition to browse that lemma’s occurrences with a translation preview for the selected row. **Esc**, **h**, or **Left** returns to the previous pane. **i** toggles interlinear display and **/** filters the verse. After opening an occurrence, use **n/N** to cycle through matching verses and see your result number, **o** to reopen the occurrence list at the last result visited, or **R** to view the matching passages. Use **Ctrl-O** and **Ctrl-I** to go back and forward between panes and passages. The optional `macula-sblgnt` resource adds a second Greek edition. Use **s** inside the word pane to switch source editions.

Genesis 1:1 has seven written words and eleven analysis rows in MACULA WLC. The first row is the prefix בְּ and the second is רֵאשִׁ֖ית. The JSONL fields `position` and `word_position` expose both levels. Instructions for alignments, source-specific morphology, licensing and maintenance are in the [lexical study guide](docs/lexical.md).

## CLI reference

| Command | Purpose |
|---|---|
| `bvim [tui [REF]] [-V A,B]` | Interactive reader. Launch with no arguments to resume. Use the explicit tui subcommand with flags. |
| `bvim INPUT` | In a terminal, open a reference, highlight a range, or browse search results for a reference list or text. Redirect output for plain CLI results. |
| `bvim read REF [-V A,B]` | Print a verse, chapter, book, range, or quoted semicolon-separated list. |
| `bvim compare REF --versions A,B,C [--diff]` | Compare the union of references. Diff output marks deletions as `[-…-]` and additions as `[+…+]`. |
| `bvim search QUERY [-V A,B] [--in SCOPE] [--limit N]` | One row per verse/edition. Add `--count` for total hits and distinct verses across all results. FTS accepts `--sort exact\|reference\|relevance`. |
| `bvim search QUERY --mode regex\|glob\|fuzzy [--tolerance N]` | Explicit pattern scans within the selected corpus. |
| `bvim setup` | Install translations and optional study resources, or open Import / Export. |
| `bvim bundle export [FILE]`, `bvim bundle import FILE` | Transfer full libraries, personal notes and bookmarks, or resources. |
| `bvim import FILE --name ID [--source SOURCE] [--license TERMS] [--versification SCHEME] [--replace]` | Validate and install a local edition or atomically update it. |
| `bvim versions`, `bvim use ID`, `bvim remove ID` | List metadata, select the default, uninstall an edition and its dependent marks/links. |
| `bvim export ID > edition.txt` | Recreate the imported UTF-8 file in source order. |
| `bvim reindex` | Rebuild the full-text index from stored verses in a transaction. |
| `bvim resource FILE --name ID --source SOURCE --license TERMS` | Install a local study resource. |
| `bvim lex REF [--word N] [--source ID] [--format text/md/jsonl]` | Analyze original-language tokens at one source reference. |
| `bvim lookup TERM` | Read dictionary entries, original-language counts and linked study resources. |
| `bvim occurrences TERM [--field FIELD] [--source ID] [--in SCOPE] [--morph CODE] [--count]` | List original tokens with their source IDs in JSONL, or select legacy translation-linked verses with `--version ID`. |
| `bvim morph CODE_OR_CATEGORY [--source ID] [--in SCOPE] [--count]` | Search tagged morphology. Both token search commands accept `--format jsonl`. |
| `bvim data list/status/verify/reindex`, `bvim data install ID [--file PATH]`, `bvim data remove ID` | Inspect, validate, index and manage local scholarly data. |
| `bvim remove-resource ID` | Remove an installed resource and its links. |
| `bvim history` | Print the jump path captured when the last reader session exited. |

Read, compare and search accept `--format text|md|jsonl`. JSONL contains translation, book_id, book, chapter, verse and text. Missing comparison text is null. `--diff` explicitly requests annotated text. Exit 0 means success, 1 means an empty search/lookup/occurrence list and 2 reports an invalid request or data error on stderr. Plain output contains no color codes. Source the matching file under `completions/` for shell subcommand completion (zsh requires compinit).

```sh
bvim 'John 3:16; Rom 8:2' --format md
bvim search '"eternal life"' --in 'John;1 John;2 John;3 John;Rev' --format jsonl
bvim search 'faith AND works' --in NT
bvim search 'NEAR("eternal life" believe, 5)'
bvim search 'believ*' --versions ASV
bvim search 'beli?ve*' --mode glob
bvim search 'begining' --mode fuzzy --tolerance 1 --in Gen
```

Both `/` and `bvim search` accept reference lists such as `Jn 3:16, 18-21; Rom 8.1-2`. The CLI prints the matching verses in the requested order. Overlapping references appear once per translation. Use `ref: John; Romans` to search for entire books. A bare book name such as `John` still searches verse text.

### References and search semantics

The canonical book ID runs from Genesis (1) to Revelation (66). Book names, common aliases and unique prefixes ignore case, periods and whitespace. Ambiguous input returns suggestions. Fuzzy suggestions require an explicit completion. A bare book or chapter selects its available rows. Explicit verse endpoints delimit inclusive ranges, including cross-chapter and cross-book ranges. The TUI lands on the first verse of a reference. The reader centers the active verse between the header and footer. Spaces also work: `bvim gen 3 2` opens Genesis 3:2, and `bvim gen 3 4 6` selects Genesis 3:4–6. Both `John 3.4` and `John 3:4` open the same verse. In the reader, `:3.4` jumps within the current book. A bare number in its command prompt means a verse in the current chapter. In a one-chapter book, the number is a verse. `Jud 3` means Jude 1:3 and `Jude 3-5` selects verses 3 through 5. `SOS` names Song of Songs (Song of Solomon), `Jdg` names Judges, and `Phi` always names Philippians (use `Phm` for Philemon).

By default, a whole-verse match ranks first, followed by contiguous token phrases, then verses containing the words separately. A prefix search prioritizes the complete token, and fuzzy search puts exact words first. Ties follow reference order. Use `:sort exact` to restore this ordering in the reader.

Plain searches include partial matches. A plain word of three or more letters can match with one intervening letter, so `ter` matches `father` by skipping the `h`. Adding a leading space, as in ` ter`, makes the query literal. It matches `a terminal`. Trailing spaces also count. Exact word matches rank ahead of partial-only results. Plain space-separated words still support implicit AND, and the substring search also finds a contiguous literal match. Keep spaces inside shell quotes, for example `bvim search ' ter'`.

Token search uses SQLite FTS5 unicode61. Double quotes delimit a token phrase (case and punctuation can normalize). Uppercase AND, OR, binary NOT, parentheses, trailing prefix stars and FTS5 NEAR groups are supported. NEAR measures intervening tokens and permits either order. `--in` accepts OT, NT, or a semicolon-separated union of references. The explicit regex mode searches verse text with Python’s case-insensitive regex engine. Glob mode matches a whole Unicode word with shell pattern syntax. Fuzzy mode compares a single word using Levenshtein distance 0–3. These three CLI modes scan the chosen range. [FTS5 query syntax](https://sqlite.org/fts5.html#full_text_query_syntax)

Verse search ignores Greek diacritics, including smooth and rough breathing marks. For example, `ο λογος` can match `ὁ λόγος`. Results and highlights preserve the edition’s spelling.

### Search in the reader

1. Press `/` to start a blank search. From an opened search hit, press `/` to return to its results and press it again to edit the query. Ctrl-U clears the line and Ctrl-W deletes the preceding word. Up or Ctrl-P recalls older queries. Down or Ctrl-N recalls newer queries. The last 100 distinct submitted queries persist across sessions.
2. Type a word, phrase, or reference list. For an exact phrase, include straight double quotes, as in `"eternal life"`. The preview shows up to 101 rows. The header counts hits across all matching editions and counts each verse reference once. Repeated highlighted regions in a verse count separately. Overlapping FTS matches share one region.
3. Press Enter to focus the full results list. In both the preview and the full list, the selected result shows its line number, and nearby results show their distance from it. Use `j`/`k` with optional counts, `gg`/`G` for first or last, and Ctrl-D/U or Ctrl-F/B to page. `u` and Ctrl-R undo and redo selection changes. Press Enter again to open the verse, or press `q`, `/`, or Esc to edit the query. Esc from the prompt returns to the passage.
4. In the reader, use `n` and `N` to visit the next or previous matching row. Press `R` to reopen the list. Matching text stays underlined and appears yellow on color terminals.

### Reader keys

| Keys | Action |
|---|---|
| j / k, ↓ / ↑ | Next / previous available verse, across book and chapter boundaries. Count prefixes multiply movement. |
| h / l, [ / ] | Previous / next chapter, previous / next book. Land on its first available verse. |
| gg / G, 16G | Edition start / end, or verse 16 in this chapter. |
| Ctrl-D / U, Ctrl-F / B (all with Ctrl) | Half / full screen in visible verse units. |
| J / K | Scroll within a long wrapped verse. |
| : | Reference or command. Up or Ctrl-P recalls older commands, and Down or Ctrl-N recalls newer ones. The last 100 distinct submitted commands persist across sessions. Ctrl-W deletes the preceding word and Ctrl-U clears the line. Matching completions appear faintly as you type, with recently used commands first. Tab cycles inline matches or inserts a single suggestion. Ctrl-F and Ctrl-B cycle all suggestions. Enter runs the command with its inline completion. |
| / | Start a blank search or return to the list from an opened search hit. In the list, press / again to edit the query. Up and Down recall search history. Ctrl-F and Ctrl-B move the preview. Enter focuses the list, and a second Enter opens the verse. Esc cancels the prompt. |
| n / N, R | Next / previous accepted search hit (counts supported), reopen full result list. In a list j/k or arrows move, Enter opens. |
| v, Space, y in results | Press v and move to select a range. Space marks or unmarks the focused row, or marks the active range. Press y to copy selected results in list order with references and edition IDs, or to copy the focused result. Esc clears the selection. |
| `:his`, `:hist`, `:history` | Browse navigation jumps with UTC timestamps. Move with j/k or the arrow keys and press Enter to return to a location. |
| Ctrl-O / Ctrl-I | Go back or forward through verse and panel jumps. Within a session, this restores the previous panel and its position, including the selected note, word, or result. Verse jumps persist across restarts. Tab sends Ctrl-I and also handles command completion when suggestions are available. Ordinary j/k motion adds no jumps. |
| `u` / Ctrl-R | Undo / redo cursor movement, including ordinary verse motions and jumps. A counted motion is one step. A new move after undo clears redo. |
| `m` | Add or remove the current verse's bookmark. Bookmarked verse numbers are underlined. |
| `M` | Browse bookmarks oldest first with UTC timestamps. Move with j/k or the arrow keys, press Enter to jump, or Esc to close. After jumping, use n/N to cycle forward or backward through bookmarks. |
| Space, `:note` | Open the current verse’s personal note in Vim. |
| `:notes [REF]` | Browse personal notes, optionally within a reference. Use `/` to find a phrase. |
| `:list add NAME` | Add the current verse, visual range, or marked search results to a named list. A list keeps insertion order and one entry per verse and translation. |
| `:list [NAME]` | Browse list names or open a list directly. Use `J` / `K` to reorder a verse, `d` to remove it, and Enter to jump to it. |
| `:list export NAME` | Copy the list as Markdown. Add ` > FILE` to write a new file, for example `:list export Life in John > life.md`. |
| `:session save NAME` | Save the current verse, translations, scope, search order, and active text query. |
| `:session [NAME]` | Browse saved study sessions or reopen one by name. Press `R` after opening a session to see its restored search results. |
| `'a` | Recall an existing named mark by letter. |
| v, y | Start/end verse selection, copy with references and edition IDs. Uses pbcopy, wl-copy or xclip. |
| `e` | Open an editable copy of the current verse, visual selection, or focused search result in Vim. Save with `:wq` to keep the edited text. Files are stored in the `edits/` directory beside the active library. |
| w / b, Enter | Move the cyan word highlight forward / backward in the first edition. Verse motions keep the same word number, using the last word of a shorter verse until the preferred position is available again. Enter inspects annotations at that exact token. Search matches within the selected word keep their underline. Enter without a word shows passage-linked entries. |
| `:scope REF`, `:sc REF` | Limit text searches and concordance results. Use `.` for the current book and `..` for the current chapter. Both commands also work inside the lexical concordance. Omit the argument to clear the limit. |
| `:sort relevance`, `:sort reference` | Order text searches by relevance or canonical reference. |
| `:theme` / `:th` | Choose high-contrast, light, terminal, monochrome, or colorful. Use j/k or the arrows and Enter to apply. The default uses light text on black. bvim saves your choice for future sessions. |
| L | Analyze the original-language verse locally. Use ? inside the pane for its controls. |
| `:show` | Open the current verse in Show Words. Copies the reference when clipboard access is available. |
| `:rec` | Open the current verse in Holy Bible.app on macOS, with the Recovery Version verse requester as a browser fallback. |
| `:lex` / `:lexicon` | Open the current verse’s lexicon on Bible Hub. |
| `:par` / `:parallel` | Open the current verse’s parallel translations on Bible Hub. |
| :lookup TERM, :occ TERM | Show lexical/dictionary entries or browse linked verses. Enter on an entry opens that resource’s linked verses. |
| `:import`, `:export` | Open the bundle import or export menu. |
| `:versions`, `:v` | Browse installed editions. Move with j/k or the arrow keys, press Enter to switch, or Esc to close. |
| :use ID, :versions A,B | Switch edition or synchronize a comparison at the cursor. |
| `V` | Cycle installed translations alphabetically, skipping editions without the current verse. |
| `c` | Compare the current verse across installed translations. The current translation stays on the left. Use h/l or ←/→ to page through the others, j/k or ↓/↑ to scroll long verses, and Esc to return. Narrow terminals stack the two translations. |
| #, H, z | Toggle verse numbers, book and chapter headings and expanded spacing. |
| vertical bar, D | Toggle column layout or wording differences. Narrow columns fall back to stacking. |
| `Q` | Quit from any reader panel. In text prompts, Q enters the letter. |
| ?, `:help`, Esc, q | Open help, cancel or close, or quit. In help, use j/k to scroll and [ / ] to jump between shortcuts, prompt controls, colon commands, and common workflows. |

The reader remembers verse numbers, headings, spacing, column layout, and wording differences per library. Newly saved study sessions also restore those settings.

On exit, bvim saves up to 100 positions in each back, forward, undo, and redo list. Launch without a reference to resume the saved cursor and its history. Launching at a different passage counts as a new jump.

Verse lists and study sessions are stored in the active library and included in full library bundles.

The reader allows 10 ms for the remaining bytes of an arrow or function key after Escape. Set `ESCDELAY` (milliseconds) to override this on slower connections.

## Import and export

Press `b` in `bvim setup` for **Import / Export**, or enter `:import` or `:export` from the reader. A full bundle restores to a new library file. Personal and resource bundles merge into the current library. [Bundle commands and conflict handling](docs/data.md#portable-library-bundles)

## Storage, data and verification

The default database is `~/.local/share/bvim/library.db`. Set `BVIM_DB` to choose another file. A new library starts empty. Local imports remain outside this repository. See [data formats and recovery](docs/data.md), [architecture and draft audit](docs/design.md), [comparison of five implementations](docs/research.md), [measured workflows](docs/performance.md) and the [prioritized roadmap](docs/roadmap.md).

```sh
python3 -m unittest discover -s tests -v
RCV_FIXTURE="/path/to/RcV.txt" python3 -m unittest discover -s tests -v
python3 bench.py "/path/to/ASV.txt"
```

The optional `RCV_FIXTURE` test verifies the known 31,103-verse Recovery Version file and checks its export byte-for-byte. The lexical suite uses attributed extracts from pinned upstream texts. Set `BVIM_LEX_FILES` to a directory containing the five pinned downloads named by resource ID to exercise the complete offline installer. Run `python3 bench.py --lexical` against an installed library for lexical timings.

The original prompt-driven reader and external-link actions remain available through `python3 legacy_ui.py` with the original translation/helper modules on PYTHONPATH. The new entry point also accepts `--print` and `--search`; its default search semantics are indexed token expressions.
