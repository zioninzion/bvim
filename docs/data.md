# Local data

## Verse files

Supply a UTF-8 plain-text file containing one complete verse per line. The import grammar is a recognized book name, horizontal whitespace, decimal chapter, colon, decimal verse, one space or tab, then nonblank text. The first separator after the verse belongs to the reference prefix. All additional whitespace belongs to the text. LF, CRLF and a final line without a newline round-trip. Identifiers support periods and spaces, including S.S., 1 Sam. and 1 Kings.

The importer streams lines, computes SHA-256, resolves canonical IDs and inserts verses and full-text postings in a single transaction. A unique edition/location constraint rejects duplicates even under different book aliases. The original line ordinal, reference prefix, text and ending permit a byte-exact export. Readers use a numeric location ordered by canonical book, chapter and verse. Chapters and verses each occupy three decimal digits. Unsupported suffixed or combined identifiers fail validation. Editions can omit a verse or use a different numbered verse. The application never splits or shifts text to force a correspondence.

Validation reports the source line for malformed records, rejects unknown/ambiguous books, and reports discontinuities in source order and chapter/verse numbering. Numeric gaps are warnings since an omission can be intentional. The file alone cannot establish whether a final verse, final chapter or whole book should have been present. The RcV integration test separately asserts its known coverage and endpoints. Use `--versification` for a source-defined scheme and `--source` for the edition/release identifier. Scheme labels document the source’s numbering and do not remap it.

An existing translation requires `--replace`. A failed replacement restores text, metadata and index. An edition carrying study links can be replaced by identical bytes. For changed text, remove the dependent resource first, then revalidate it against the new edition. Removing an edition removes its dependent marks, bookmarks and associations. Retain original files for reinstallation. A database backup can be made with SQLite’s online backup command or by copying the closed database after all bvim processes have exited. Use `bvim reindex` for a damaged FTS index when the underlying verse table remains readable. Preserve a damaged library separately before restoring from a backup.

Schema versions 1 and 2 migrate through version 3. The version 4 migration adds lexical tables and indexes in a transaction. See [original-language resources and alignment import](lexical.md). Version 5 introduced an FTS5 trigram index for partial search when SQLite supports that tokenizer. Version 6 rebuilds the search indexes with Greek diacritics folded. Version 7 adds timestamped verse bookmarks. Older SQLite builds and one- or two-character queries use a scoped scan for substrings. Plain words of three or more letters also check for matches with one extra letter within the matched word. A newer unknown schema produces an error. The version list shows default marker, ID, source, license, digest and versification.

## Study resources

Each JSON line contains a unique term within its named resource, a kind (`lexicon`, `dictionary` or `cross-reference`), a body and optional references. A term can be a Greek/Hebrew lemma, a Strong’s identifier or a topical headword. Put published transliteration, glosses and definitions in the body with their attribution. Each reference names an installed edition and a single existing verse. Morphology codes retain the provider’s vocabulary. To associate evidence with a particular word, include both a one-based whitespace-token position and its exact surface, including punctuation. Validation rejects a mismatched surface. Passage-level links remain available when word alignment is absent.

For a reproducible exercise, install the following explicitly synthetic data in a temporary library. The placeholder annotations demonstrate the mechanics only.

```sh
export BVIM_DB="$(mktemp -d)/demo.db"
printf 'John 1:1 token sample\nJohn 1:2 other token\n' > "${BVIM_DB%/*}/demo.txt"
bvim import "${BVIM_DB%/*}/demo.txt" --name DEMO
cat > "${BVIM_DB%/*}/demo.jsonl" <<'JSON'
{"term":"sample-entry","kind":"lexicon","body":"Synthetic annotation for testing","references":[{"version":"DEMO","ref":"Jn 1:1","position":1,"surface":"token","morph":"TEST"},{"version":"DEMO","ref":"Jn 1:2","position":2,"surface":"token","morph":"TEST"}]}
JSON
bvim resource "${BVIM_DB%/*}/demo.jsonl" --name demo --source "Synthetic exercise" --license "Example"
bvim lookup sample-entry
bvim occurrences sample-entry --version DEMO --morph TEST
bvim tui Jn1:1
```

Press w, Enter, Enter, j, Enter to follow the selected token to the other linked verse. Ctrl-O returns to the source verse. The occurrences list counts distinct linked verses. An English search hit alone supplies no original-language evidence.

## Interactive setup catalog

A terminal launch opens setup when the active library has no translations. Select translations and resources by number. Separate numbers or inclusive ranges with spaces or commas, such as `1-3,5`. Selecting a number again removes it from the queue. Press `i` to install the selections or `c` to clear them. Type an abbreviation such as `WEB` or a name such as `American Standard Version` to filter the list, then pick a number. Press Enter while filtering to show the full menu. Press `l` to select local verse-per-line files. Enter a path, a glob such as `*.txt`, or a regex such as `re:^(KJV|YLT)\.txt$`. Patterns match filenames in the current directory. A blank entry lists `.txt` files for selection by number or range. The filename stem becomes the translation ID, with spaces and other unsupported characters replaced by underscores. Enter finishes setup once a translation is installed. Use `bvim setup` to add resources to any library. Successful imports remain installed if another item fails. Failed items stay selected for retry. Quitting discards pending selections.

The six English catalog downloads use SHA-256-verified XML files from [thiagobodruk/bible at revision 4c8b8a](https://github.com/thiagobodruk/bible/tree/4c8b8a4a7bd75fee381e1b55523b152191d6a1a5/xml). Each edition records its exact source URL and the text’s rights notice. KJV is public domain outside the UK, where Crown rights apply. [ASV](https://ebible.org/asv/) · [WEB](https://worldenglish.bible/) · [BSB](https://berean.bible/licensing.htm) · [KJV](https://ebible.org/eng-kjv2006/copr.htm) · [Darby](https://ebible.org/engDBY/copyright.htm) · [YLT](https://ebible.org/engylt/copyright.htm) · [UK Crown rights](https://assets.cambridge.org/97805212/28626/copyright/9780521228626_copyright_info.pdf)

**OSHB** installs the public-domain Westminster Leningrad Codex text from the SHA-256-verified [Open Scriptures Hebrew Bible v2.2 OSIS release](https://github.com/openscriptures/morphhb/releases/tag/v.2.2). It contains 23,213 verses across 39 books, uses Masoretic verse numbering (`wlc:masoretic`), and follows bvim’s canonical book order. The conversion preserves vowel points, cantillation, and punctuation, keeps the written *ketiv*, and omits *qere* alternatives, notes, morphology and lemma markup. Use `bvim export OSHB > OSHB.txt` for a UTF-8 verse-per-line copy. [Upstream license and attribution](https://github.com/openscriptures/morphhb/blob/master/LICENSE.md)

The main menu shows the public-domain download options. Manual search also indexes the other editions named in the pinned upstream README. Select a result marked `local file required` to import a verse-per-line file you have permission to use. For example, search for `ESV` or `English Standard Version`. Crossway’s digital permissions govern full-text use. [Crossway permissions](https://www.crossway.org/permissions/)

The English catalog XML provides numeric chapter and verse labels. Some labels differ from the published editions because numbering can shift after an omission. For example, the ASV and BSB snapshots label the story’s next verse as John 5:4 after omitting the conventional verse 4. The installer preserves the XML labels, and `bvim versions` displays the source-specific numbering scheme. Use a locally supplied edition with published numbering when precise reference parity matters.

**NESTLE1904** installs Eberhard Nestle’s public-domain 1904 Greek New Testament from a pinned, SHA-256-verified copy of James Tauber’s Greek Learner Texts edition. It preserves Greek accents, punctuation, and source verse numbering across 7,943 verses in all 27 New Testament books. [Upstream text](https://github.com/jtauber/gnt-texts/blob/f4f29f0b04dab49b5e60dab1661911ce4707c8a7/nestle1904.txt)

## Portable library bundles

Open **Import / Export** with `b` in `bvim setup`, or use `:import` and `:export` from the reader. Save any open Vim notes before exporting so their latest contents are on disk. Bundles carry a format manifest and checksums.

Press Enter at the export filename prompt or omit the filename from `bvim bundle export` to save a dated `bvim-<scope>-*.zip` file in the current directory. BVim appends `.zip` to supplied names that lack the extension.

| Scope | Includes | Import behavior |
|---|---|---|
| Full | Installed translations and study resources, lexical corpora, dictionaries, alignments, settings, bookmarks, and personal-note files | Restore to a new database path and adjacent notes directory. BVim rebuilds the search indexes locally. Open the restored library with `BVIM_DB=/path/to/restored.db bvim`. |
| Personal | Saved notes and timestamped bookmarks tied to installed editions | Match by edition digest and verse reference, allowing an edition to be renamed. Report missing or ambiguous matches. Keep the earlier timestamp for duplicate bookmarks and save conflicting notes alongside the local note as `.conflict-….txt` copies. |
| Resources | All or selected translations, study resources, and lexical sources, including the dependencies of selected study resources | Merge into the current library. An edition or lexicon with the same ID and a different digest stops the import. An existing study resource with the same ID is kept and reported. |

```sh
bvim bundle export full.zip
bvim bundle import full.zip --into restored.db

bvim bundle export personal.zip --scope personal
bvim bundle import personal.zip --dry-run
bvim bundle import personal.zip

bvim bundle export greek.zip --scope resources --select edition:NESTLE1904 --select lexicon:macula-greek
bvim bundle import greek.zip
```

Repeat `--select` for each resource. Use `edition:`, `lexicon:`, or `study:` to distinguish IDs shared by different types. Omit `--select` to include all resources. Full and resource bundles carry a SQLite snapshot and currently require the same BVim database schema version. Keep bundles containing personal data private and check the source license before sharing resource bundles.
