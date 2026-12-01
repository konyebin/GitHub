"""Command line interface: ``pii-anonymizer <files or folders...>``."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Callable

from . import __version__
from .engine import Engine
from .paths import default_input_dir, default_output_dir, is_inside, open_in_file_manager
from .policy import Policy
from .extractors import registry
from .extractors.dedupe import find_duplicate
from .extractors.base import (
    candidate_name, candidate_path, clear_resume_copies, is_anonymized_output, wipe_folder, number_of, output_extension, anonymized_path, uses_anonymized_name,
)
from .linking import SHEET_EXTENSIONS, CandidateLinker
from .report import FileResult, print_console


def discover(paths: list[Path], skip_dir: Path | None = None) -> tuple[list[Path], list[FileResult]]:
    """Expand files/folders into processable files; report anything skipped on purpose."""
    files: list[Path] = []
    skipped: list[FileResult] = []

    def consider(p: Path, explicit: bool) -> None:
        if p.name.startswith(("~$", ".")):
            return
        if skip_dir is not None and is_inside(p, skip_dir):  # already-anonymized outputs are never anonymized again
            if explicit:
                skipped.append(FileResult(str(p), status="skipped", notes=["already in the anonymized files folder"]))
            return
        if is_anonymized_output(p):
            if explicit:
                skipped.append(FileResult(str(p), status="skipped", notes=["already an anonymized output (named candidateN or ending in '__'); rename it if it is really an original"]))
            return
        suffix = p.suffix.lower()
        if registry.handler_for(suffix):
            files.append(p)
        elif suffix in registry.UNSUPPORTED:
            skipped.append(FileResult(str(p), status="skipped", notes=[registry.UNSUPPORTED[suffix]]))
        elif explicit:
            skipped.append(FileResult(str(p), status="skipped", notes=[f"unsupported file type '{p.suffix}'"]))

    for raw in paths:
        p = raw.expanduser()
        if p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file() and not any(part.startswith(".") for part in child.relative_to(p).parts):
                    consider(child, explicit=False)
        elif p.is_file():
            consider(p, explicit=True)
        else:
            skipped.append(FileResult(str(p), status="error", notes=["path not found"]))
    return files, skipped


def start_fresh(out_dir: Path, inputs: list[Path]) -> int:
    """Empty the anonymized files folder of Word and Excel files before a run saves new copies. Returns how many files
    were removed.

    In the configured anonymized folder every ``.docx`` and ``.xlsx`` file goes (see ``base.wipe_folder``). A different
    ``-o`` folder only loses its ``candidateN`` copies, because an explicit folder may hold anything. Nothing more than
    that is removed if an input file lives in the folder, or the folder is the user's home or the filesystem root.
    """
    target = out_dir.resolve()
    full = target == default_output_dir().resolve() and target not in (Path.home().resolve(), Path(target.anchor))
    if full and any(is_inside(Path(p), out_dir) for p in inputs):
        print(f"not deleting everything in {out_dir}: an input file is inside it (only earlier resume copies are removed)", file=sys.stderr)
        full = False
    return wipe_folder(out_dir) if full else clear_resume_copies(out_dir)


def run(
    paths: list[Path],
    out_dir: Path | None = None,
    dry_run: bool = False,
    use_ner: bool = True,
    aggressive_names: bool = False,
    engine: Engine | None = None,
    policy: Policy | None = None,
    namer: Callable[[Path, str], Path] | None = None,
    link: bool = True,
    linker: CandidateLinker | None = None,
    fresh: bool = False,
) -> list[FileResult]:
    """Process files. Each output is named ``candidateN.<ext>`` (lowest free N in the output folder) unless ``namer``
    (``(source, extension) -> destination``) says otherwise. A new ``candidateN`` that is the same document as one
    already saved (same type, size within 5%, same first five sentences; see ``extractors.dedupe``) replaces it and keeps
    its number instead of being saved twice. Linked candidates keep the number their link gave them.

    When the batch holds spreadsheets and other files, a person whose exact name appears in both is linked: the resume is
    saved as ``candidateN`` and the name becomes ``[CANDIDATE N]`` in every file of the batch (see ``linking``). Pass
    ``linker`` to supply an already planned linker (the GUI does); the link table is never saved.

    ``fresh`` first deletes the earlier Word and Excel files from the anonymized files folder (see ``start_fresh``) when there is something to process (a dry
    run included; not with ``--in-place``, which has no anonymized folder), so every run starts numbering from 1 and
    nothing from an older run is left to confuse the links.
    """
    files, results = discover(paths, skip_dir=default_output_dir())
    if not files:
        return results
    if fresh and out_dir is not None:
        cleared = start_fresh(out_dir, paths)
        if cleared:
            print(f"removed {cleared} earlier file(s) from {out_dir} before saving fresh copies", file=sys.stderr)
    engine = engine or Engine(use_ner=use_ner, aggressive_names=aggressive_names, policy=policy)
    if out_dir and not dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
    taken: set[int] = set()  # numbers handed out in this run (files are only written after processing)
    taken_names: set[str] = set()  # anonymized_<name> workbook names handed out in this run
    if linker is None and link and CandidateLinker.applies_to(files):
        linker = CandidateLinker()
        linker.plan(files, engine.with_linker(None), out_dir or files[0].parent, taken)
    elif linker is not None:
        taken |= {n for f in files if (n := linker.number_for_file(f)) is not None} | linker.sheet_numbers
    if linker is not None and (linker.active or linker.ambiguous):
        engine = engine.with_linker(linker)
    else:
        linker = None
    linked_numbers = {n for f in files if linker and (n := linker.number_for_file(f)) is not None}
    for src in files:
        handler = registry.handler_for(src.suffix)
        dst, fixed = None, None
        if not dry_run:
            ext = output_extension(src, getattr(handler, "output_extension", None))
            fixed = linker.number_for_file(src) if linker else None
            if fixed is not None:
                dst = (out_dir or src.parent) / candidate_name(fixed, ext, linker.tag_for_file(src))
            elif uses_anonymized_name(ext) and namer is None:
                dst = anonymized_path(out_dir or src.parent, src, ext, taken_names)
            else:
                dst = namer(src, ext) if namer else candidate_path(out_dir or src.parent, ext, taken)
        try:
            findings, notes = handler.process(src, dst, engine)
        except Exception as exc:  # one bad file must not stop the batch
            if dst is not None and dst.exists():
                dst.unlink()
            if dst is not None and (n := number_of(dst)) is not None and n not in linked_numbers:
                taken.discard(n)  # give the number back so it is not skipped (linked numbers stay reserved)
            results.append(FileResult(str(src), status="error", notes=[f"{type(exc).__name__}: {exc}"]))
            continue
        if dst is not None and fixed is None and namer is None and number_of(dst) is not None and dst.exists():
            twin = find_duplicate(dst, dst.parent)
            if twin is not None:  # the same document as an earlier run: overwrite it and keep its number
                os.replace(dst, twin)
                taken.discard(number_of(dst))
                notes = [*notes, f"same document as {twin.name}: replaced it instead of saving a duplicate"]
                dst = twin
        if linker is not None:
            if linker.number_for_file(src) is not None:
                notes.append(f"linked to a spreadsheet by name: the name reads [CANDIDATE {linker.number_for_file(src)}] in both")
            elif linker.ambiguous and src.suffix.lower() in SHEET_EXTENSIONS:
                notes.append(f"{linker.ambiguous} name(s) matched more than one resume and were not linked")
        anonymized = [f for f in findings if f.status == "anonymized"]
        kept = [f for f in findings if f.status == "kept"]
        status = "dry-run" if dry_run else ("anonymized" if anonymized else "clean")
        results.append(FileResult(str(src), str(dst or ""), status, anonymized, kept, notes))
    return results


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="pii-anonymizer",
        description=(
            "Anonymize emails, phone numbers, LinkedIn links and first/last names from "
            f"{', '.join(registry.supported_extensions())} files, entirely offline. "
            "Each anonymized copy is saved in the 'anonymized files' folder as candidate1, candidate2, ... (the lowest free "
            "number; workbooks are saved as anonymized_<original name>.xlsx); Word and PowerPoint files keep their type, "
            "PDF and text files become .docx."
        ),
    )
    ap.add_argument("paths", nargs="*", type=Path, help=f"files or folders (folders are searched recursively); default: the input folder from the settings file ({default_input_dir() or 'PII_ANONYMIZER_INPUT is not set'})")
    ap.add_argument("-o", "--output-dir", type=Path, help=f"write the candidateN copies here (default: {default_output_dir()})")
    ap.add_argument("--open", action="store_true", help="open the anonymized files folder when finished")
    ap.add_argument("--in-place", action="store_true", help="save the candidateN copies next to the originals instead of in the anonymized files folder")
    ap.add_argument("--dry-run", action="store_true", help="detect and summarize only; write no anonymized files")
    ap.add_argument("--show-values", action="store_true", help="print the original values that were removed (off by default: terminal history is a log too)")
    ap.add_argument("--no-ner", action="store_true", help="skip spaCy NER (faster; dictionary and context rules only)")
    ap.add_argument("--aggressive-names", action="store_true", help="trust every NER hit and treat mid-sentence capitalized ambiguous names as names")
    ap.add_argument("--allowlist", type=Path, action="append", default=[], metavar="FILE",
                    help="extra rules file: one phrase per line is never anonymized, '!phrase' is always anonymized "
                         "(also read: ~/.pii-anonymizer/allowlist.txt)")
    ap.add_argument("--no-exclusions", action="store_true",
                    help="also anonymize schools, companies, places and other organization-looking names")
    ap.add_argument("--no-link", action="store_true",
                    help="do not link resumes to spreadsheets: by default a person whose exact name is in both a resume "
                         "and a spreadsheet of the same run becomes [CANDIDATE N] in both, and the resume is saved as "
                         "candidateN (the link is kept in memory for the run only). Also turns off numbering of "
                         "spreadsheet-only candidates ([CANDIDATE N]) and recruiters ([RECRUITER N])")
    ap.add_argument("--keep-old", action="store_true",
                    help="do not delete the earlier .docx and .xlsx files from the anonymized files folder first (by default every run "
                         "does, so numbering starts again at 1)")
    ap.add_argument("-q", "--quiet", action="store_true", help="print only per-file totals, not every finding")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    if not args.paths:
        source = default_input_dir()
        if source is None:
            ap.error("no files given and PII_ANONYMIZER_INPUT is not set (see .env.example)")
        args.paths = [source]
        print(f"no files given: reading from {source}")
    out_dir = None if args.in_place else (args.output_dir or default_output_dir())
    results = run(
        args.paths,
        out_dir=out_dir,
        dry_run=args.dry_run,
        use_ner=not args.no_ner,
        aggressive_names=args.aggressive_names,
        link=not args.no_link,
        policy=Policy.load(args.allowlist, exclusions=not args.no_exclusions),
        fresh=not args.keep_old,
    )
    print_console(results, show_values=args.show_values, verbose=not args.quiet)  # screen only; nothing is logged to disk
    if out_dir is not None and not args.dry_run and any(r.output for r in results):
        print(f"anonymized copies saved in: {out_dir}")
        if args.open:
            open_in_file_manager(out_dir)
    if not results:
        print("nothing to do: no supported files found", file=sys.stderr)
        return 1
    return 1 if any(r.status == "error" for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
