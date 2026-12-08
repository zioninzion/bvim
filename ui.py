"""Offline Bible reader, concordance and translation manager."""

import json
import sqlite3
import sys
from contextlib import closing

import lexical
import library
import study
from refs import atlcs_passage, bounds, label, launch_target, names, parts, search_ranges


def record(k, version, text):
    b, c, v = parts(k)
    return {
        "translation": version,
        "book_id": b,
        "book": names[b],
        "chapter": c,
        "verse": v,
        "text": text,
    }


def emit(rows, fmt):
    for k, version, text in rows:
        if fmt == "jsonl":
            print(json.dumps(record(k, version, text), ensure_ascii=False))
        else:
            text = text if text is not None else "[missing]"
            ref = f"{label(k)} [{version}]"
            print(f"**{ref}** {text}" if fmt == "md" else f"{ref} {text}")


def parser():
    import argparse
    from pathlib import Path

    import lexcli

    p = argparse.ArgumentParser(prog="bvim", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    lexcli.arguments(sub)
    sub.add_parser(
        "setup", help="interactively install translations and study resources"
    )
    bundle = sub.add_parser("bundle", help="import or export portable library bundles")
    actions = bundle.add_subparsers(dest="action", required=True)
    writer = actions.add_parser("export")
    writer.add_argument(
        "file", nargs="?", type=Path,
        help="ZIP path (default: dated name in the current directory)",
    )
    writer.add_argument("--scope", choices=("full", "personal", "resources"), default="full")
    writer.add_argument("--select", action="append", default=[], metavar="RESOURCE")
    loader = actions.add_parser("import")
    loader.add_argument("file", type=Path)
    loader.add_argument("--into", type=Path, metavar="NEW_LIBRARY")
    loader.add_argument("--dry-run", action="store_true")
    sub.add_parser("history")
    sub.add_parser("reindex")
    pronunciation = sub.add_parser("pronunciations", help="install a local ATLCS pronunciation dictionary")
    pronunciation.add_argument("file")
    i = sub.add_parser("import")
    i.add_argument("file", type=Path)
    i.add_argument("--name", required=True)
    i.add_argument("--source", default="")
    i.add_argument("--license", default="User supplied")
    i.add_argument("--versification", default="unspecified")
    i.add_argument("--replace", action="store_true")
    for cmd in ("versions", "use", "remove", "export"):
        q = sub.add_parser(cmd)
        if cmd != "versions":
            q.add_argument("name")
    for cmd in ("tui", "read", "compare", "search"):
        q = sub.add_parser(cmd)
        q.add_argument("input", nargs="*" if cmd == "tui" else "+")
        q.add_argument("--versions", "-V")
        if cmd != "tui":
            q.add_argument("--format", choices=["text", "md", "jsonl"], default="text")
        if cmd == "compare":
            q.add_argument("--diff", action="store_true")
        if cmd == "search":
            q.add_argument("--in", dest="scope")
            q.add_argument("--limit", type=int)
            q.add_argument(
                "--count",
                action="store_true",
                help="print total hits and distinct verses",
            )
            q.add_argument(
                "--mode", choices=["fts", "regex", "glob", "fuzzy"], default="fts"
            )
            q.add_argument(
                "--sort", choices=("exact", "reference", "relevance"), default="exact"
            )
            q.add_argument("--tolerance", type=int, default=1)
    q = sub.add_parser("resource")
    q.add_argument("file")
    for field in ("name", "license", "source"):
        q.add_argument("--" + field, required=True)
    sub.add_parser("remove-resource").add_argument("name")
    sub.add_parser("lookup").add_argument("term")
    q = sub.add_parser("occurrences")
    q.add_argument("term")
    q.add_argument("--version")
    lexcli.filters(q)
    q.add_argument(
        "--field",
        choices=("auto", "lemma", "strong", "surface", "normalized"),
        default="auto",
    )
    q.add_argument("--morph")
    return p, sub.choices


def run_tui(db, versions=None, value="", *, mark_results=False):
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ValueError("Interactive reader requires a terminal. Use bvim read REF.")
    if not db.execute("SELECT 1 FROM editions LIMIT 1").fetchone():
        from setup_library import run as setup

        if not setup(db):
            return 0
    if versions:
        selected = [library.edition(db, v.strip()) for v in versions.split(",")]
    else:
        selected = [library.edition(db)]
        saved = db.execute("SELECT value FROM settings WHERE key='panes'").fetchone()
        if saved:
            installed = {r[0] for r in db.execute("SELECT name FROM editions")}
            selected = [v for v in json.loads(saved[0]) if v in installed] or selected
    import reader

    reader.open_reader(db, selected, value, mark_results=mark_results)
    return 0


def run(db, a):
    cmd = a.cmd
    mark_results = False
    if cmd in ("read", "tui", "compare", "search"):
        shared = atlcs_passage(" ".join(a.input))
        if shared:
            version, keys = shared
            try:
                version = library.edition(db, version)
            except ValueError:
                raise ValueError(f"Install {version.upper()} with bvim setup to open this ATLCS link") from None
            if a.versions and a.versions.casefold() != version.casefold():
                raise ValueError(f"This link specifies {version}. Omit --versions to open it.")
            present = {k for k, _ in library.passage(db, version, (keys[0], keys[-1]))}
            for k in keys:
                if k not in present:
                    raise ValueError(f"{label(k)} is unavailable in {version}")
            mark_results = len(keys) > 1 and keys[-1] - keys[0] + 1 != len(keys)
            reference = "; ".join(map(label, keys)) if mark_results else label(keys[0])
            if len(keys) > 1 and not mark_results:
                reference += "-" + str(keys[-1] % 1000)
            a.input, a.versions = [reference], version
    if cmd == "tui":
        return run_tui(db, a.versions, " ".join(a.input), mark_results=mark_results)
    if cmd == "pronunciations":
        import pronunciations
        print(f"{pronunciations.install(db, a.file)} pronunciation headwords installed")
        return 0
    if cmd == "setup":
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise ValueError("Library setup requires an interactive terminal.")
        from setup_library import run as setup

        setup(db)
        return 0
    if cmd == "bundle":
        from bundles import export_bundle, import_bundle

        if a.action == "export":
            print(export_bundle(db, a.file, a.scope, a.select))
        else:
            print("\n".join(import_bundle(db, a.file, into=a.into, dry_run=a.dry_run)))
        return 0
    if cmd in ("data", "lex", "morph", "lookup", "occurrences"):
        import lexcli

    if cmd == "data":
        return lexcli.data(db, a)
    if cmd == "lex":
        return lexcli.analyze(db, a)
    if cmd == "morph":
        return lexcli.hits(db, a)
    if cmd == "history":
        from reader import NAVIGATION_LIMIT, navigation_time

        settings = dict(db.execute(
            "SELECT key,value FROM settings WHERE key IN ('navigation_history','history')"
        ))
        saved = json.loads(settings.get("navigation_history", "{}"))
        positions = [*saved.get("back", [])]
        if saved.get("current"):
            positions.append(saved["current"])
        if not positions:
            positions = json.loads(settings.get("history", "[]"))
        for versions, k, *stamp in positions[-NAVIGATION_LIMIT:]:
            print(label(k), ",".join(versions), navigation_time(stamp[0] if stamp else None), sep="\t")
    elif cmd == "reindex":
        with db:
            db.execute("INSERT INTO idx(idx) VALUES('rebuild')")
            if library.has_substring_index(db):
                db.execute("INSERT INTO substring_idx(substring_idx) VALUES('rebuild')")
    elif cmd == "import":
        n, warnings = library.install(
            db, a.file, a.name, a.source, a.license, a.replace, a.versification
        )
        for warning in warnings:
            print(warning, file=sys.stderr)
        print(f"{a.name}: {n} verses, {len(warnings)} warnings, 0 duplicates")
    elif cmd == "resource":
        print(study.load(db, a.file, a.name, a.source, a.license), "entries")
    elif cmd == "remove-resource":
        with db:
            if not db.execute("DELETE FROM resources WHERE id=?", (a.name,)).rowcount:
                raise ValueError("Unknown resource")
    elif cmd == "lookup":
        rows = study.lookup(db, a.term)
        for row in rows:
            print(*row, sep="\t")
        definitions = lexical.definitions(db, a.term)
        for d in definitions:
            print(
                d["strong"],
                d["lemma"],
                d["transliteration"],
                d["derivation"],
                d["definition"],
                d["kjv"],
                d["source"],
                sep="\t",
            )
        stats = lexical.summary(db, a.term)
        for source, tokens, verses, first, codes in stats:
            print(
                f"{source}: {lexcli.count_label(tokens, verses)} · first at {label(first)}"
            )
            print("Morphology", ", ".join(sorted(codes.split(","))), sep="\t")
        return 0 if rows or definitions or stats else 1
    elif cmd == "occurrences":
        native = (
            a.field != "auto"
            or a.source
            or a.format == "jsonl"
            or a.count
            or (not a.version and lexical.has_tokens(db, a.term))
        )
        if native:
            if a.version:
                raise ValueError(
                    "--version selects translation-linked annotations. Use --source for original tokens."
                )
            return lexcli.hits(db, a)
        if (
            not a.version
            and not db.execute("SELECT 1 FROM editions LIMIT 1").fetchone()
        ):
            return lexcli.hits(db, a)
        rows = study.occurrences(
            db, a.term, library.edition(db, a.version), a.scope, a.morph
        )
        for (k,) in rows:
            print(label(k))
        return 0 if rows else 1
    elif cmd == "versions":
        for row in db.execute(
            "SELECT name,source,license,digest,versification FROM editions ORDER BY name"
        ):
            print("*" if row[0] == library.edition(db) else "-", *row, sep="\t")
    elif cmd in ("use", "remove", "export"):
        version = library.edition(db, a.name)
        with db:
            if cmd == "use":
                db.execute("DELETE FROM settings WHERE key='panes'")
                db.execute(
                    "INSERT OR REPLACE INTO settings VALUES('default',?)", (version,)
                )
            elif cmd == "remove":
                db.execute("DELETE FROM editions WHERE name=?", (version,))
            else:
                for (line,) in db.execute(
                    "SELECT prefix||text||ending FROM verses WHERE version=? ORDER BY seq",
                    (version,),
                ):
                    sys.stdout.buffer.write(line.encode("utf8"))
    else:
        versions = (
            [library.edition(db, v.strip()) for v in a.versions.split(",")]
            if a.versions
            else [library.edition(db)]
        )
        if cmd in ("compare", "read") and len(versions) > 1:
            schemes = [
                db.execute(
                    "SELECT versification FROM editions WHERE name=?", (v,)
                ).fetchone()[0]
                for v in versions
            ]
            if len(set(schemes)) > 1 or "unspecified" in schemes:
                print(
                    "Comparing numeric references. Versification: "
                    + ", ".join(f"{v}={s}" for v, s in zip(versions, schemes)),
                    file=sys.stderr,
                )
        value = " ".join(a.input)
        if cmd == "search":
            if a.limit is not None and a.limit < 1:
                raise ValueError("--limit must be positive")
            if a.sort == "relevance" and a.mode != "fts":
                raise ValueError("Relevance sorting requires --mode fts")
            if a.count or (a.format == "text" and sys.stdout.isatty()):
                if a.mode == "fts":
                    counts = library.search_counts(db, versions, value, a.scope)
                else:
                    from patterns import scan_counts

                    counts = scan_counts(
                        db, versions, value, a.scope, a.mode, a.tolerance
                    )
                if a.count:
                    print(
                        json.dumps(counts._asdict()) if a.format == "jsonl" else counts
                    )
                    return 0 if counts.verses else 1
                print(counts, file=sys.stderr)
            if a.mode == "fts":
                rows = library.search(
                    db, versions, value, a.scope, a.limit or -1, sort=a.sort
                )
            else:
                from patterns import scan

                rows = list(
                    scan(
                        db,
                        versions,
                        value,
                        a.scope,
                        a.limit,
                        a.mode,
                        a.tolerance,
                        sort=a.sort,
                    )
                )
            emit(rows, a.format)
            return 0 if rows else 1
        else:
            ranges = search_ranges("ref:" + value.removeprefix("ref:"))
            for limits in ranges:
                results = {v: dict(library.passage(db, v, limits)) for v in versions}
                keys = sorted(set().union(*results.values()))
                if not keys:
                    raise ValueError(f"No installed verses at {value}")
                for edge in limits:
                    if edge % 1000 not in (0, 999) and edge not in keys:
                        raise ValueError(f"Unavailable endpoint {label(edge)}")
                if getattr(a, "diff", False):
                    from layout import differences

                    for k in keys:
                        base = results[versions[0]].get(k)
                        for v in versions[1:]:
                            if base is not None and k in results[v]:
                                results[v][k] = differences(base, results[v][k])
                emit(
                    ((k, v, results[v].get(k)) for k in keys for v in versions),
                    a.format,
                )
    return 0


def parse_args(argv):
    p, commands = parser()
    if "--print" in argv or "--search" in argv:
        flag = "--search" if "--search" in argv else "--print"
        argv.remove(flag)
        argv.insert(0, "search" if flag == "--search" else "read")
    elif argv[0] not in commands and not argv[0].startswith("-"):
        printing = any(arg == "--format" or arg.startswith("--format=") for arg in argv)
        if sys.stdin.isatty() and sys.stdout.isatty() and not printing:
            argv.insert(0, "tui")
        else:
            read_args = p.parse_args(["read", *argv])
            passage, query = launch_target(" ".join(read_args.input))
            if passage is None and not atlcs_passage(" ".join(read_args.input)):
                argv = ["search", query, "--format", read_args.format]
                if read_args.versions:
                    argv.extend(["--versions", read_args.versions])
            else:
                argv.insert(0, "read")
    return p.parse_args(argv)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        args = parse_args(argv) if argv else None
        with closing(library.connect()) as db:
            return run(db, args) if args is not None else run_tui(db)
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return 0
    except (ValueError, OSError, sqlite3.Error) as e:
        print(f"bvim: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
