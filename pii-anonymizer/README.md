# pii-anonymizer

A local, offline PII anonymizer. It removes **emails, phone numbers, LinkedIn links, and first/last names** from
`.docx`, `.pptx`, `.xlsx`, `.pdf` (plus `.txt`/`.md`) files, saves an anonymized copy of each (Word, PowerPoint and Excel keep their type; PDF and text files become `.docx`), and shows you
exactly what was removed and from which file.

Nothing leaves your machine: no API calls, no cloud services. Models and name lists are installed once and then
everything runs offline (there is a test that fails if the run touches the network).

## Install

Needs Python 3.13 (spaCy's dependencies do not build on 3.14 yet).

```bash
cd ~/Documents/GitHub/pii-anonymizer
python3.13 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m spacy download en_core_web_md     # English NER
.venv/bin/python -m spacy download xx_ent_wiki_sm     # multilingual NER
```

If a spaCy model is missing the tool warns and falls back to dictionary and context rules for names.

## Use the GUI (browser, still 100% local)

```bash
.venv/bin/pii-anonymizer-gui
```

This starts a small server on `127.0.0.1` (your machine only) and opens it in your browser. Then:

1. Drag and drop any number of `.docx`, `.pptx`, `.xlsx`, `.pdf`, `.txt`, `.md` files (or click to choose them). Add more at any time.
2. Watch each file process; the **Files** list shows its status, counts per type, and a download link for the anonymized copy.
2b. While files load, the file list shows each one as waiting, working or done, with a progress bar and a "Done loading" message at the end.
3. The **findings table** shows everything that was removed: file, type, the original value, what replaced it, where
   it was (page, slide, paragraph, metadata), and which detector fired. Click a file to focus on it, filter by type,
   search any text, and click column headers to sort.
4. Download `anonymized-files.zip` if you want it. There is no report file to download. **Mask values** hides the originals on screen.
5. Every row has a **Status** column in plain text: Anonymized or Kept. When you choose Keep/Anonymize for a row but have not saved,
   the old status is crossed out with the new one next to it ("~~Anonymized~~ -> Kept (not saved yet)"). Pressing Save re-checks
   the files one at a time (progress bar, per-file working/done) and the statuses change once it finishes.
   Rows marked **kept** looked like names but were left alone (a school, company, place, or something on your
   allowlist), with the reason shown. Tick the rows you want to change, press **Keep selected** (never anonymize) or
   **Anonymize selected**, and repeat as needed; nothing is re-processed yet. When you are done press **Save**: kept
   items are added to your allowlist (below), "anonymize" choices apply to this session only and are stored nowhere, every
   file is re-checked once, and a green message says when it is finished and safe to close the tab. The browser warns you if you try to leave with unsaved choices.
6. **Clear session** deletes everything the app stored. Closing the tab or quitting the server also removes it.

Every anonymized file is also saved to the `anonymized files` folder automatically (the page shows the path), so you can
download from the browser or just pick them up there. Options: `--port 9000`, `--no-browser`, `--no-ner`. Uploaded
originals live in a private temp folder (kept so a decision can re-run the files) until you clear the session or quit;
clearing the session does not delete the saved copies. The server
refuses requests from other hosts or other websites.

## Use the command line

```bash
# One file, a list of files, or whole folders (recursive)
.venv/bin/pii-anonymizer resume.docx deck.pptx ~/Documents/candidates/

# See what would be removed without writing anything
.venv/bin/pii-anonymizer ~/Documents/candidates/ --dry-run

# Also print the removed values (by default the screen shows only the type and location)
.venv/bin/pii-anonymizer resume.docx --show-values
```

**Input and output folders (settings file).** Folder locations live in a git-ignored **`.env`** file in the project
root, not in the code. Copy `.env.example` to `.env` and set the folders once:

```
PII_ANONYMIZER_BASE=/path/to/your/folder
PII_ANONYMIZER_INPUT=${PII_ANONYMIZER_BASE}/resume      # originals are read from here
PII_ANONYMIZER_OUT=${PII_ANONYMIZER_BASE}/anonymized      # candidateN copies are saved here
# PII_ANONYMIZER_RULES=...   (default: ~/.pii-anonymizer/allowlist.txt)
```

With that in place, `pii-anonymizer` with **no arguments** anonymizes everything in the input folder, and the GUI shows a
**Anonymize input folder** button that does the same. Real environment variables override the file, and `PII_ANONYMIZER_ENV`
points to a different settings file. Without settings the output goes to `anonymized files/` in the project.

**Where files go.** Anonymized copies are saved in `PII_ANONYMIZER_OUT`, or by default the **`anonymized files`** folder inside this project
(`pii-anonymizer/anonymized files/`), named **`candidate1`, `candidate2`, ...** (a new file takes the lowest unused
number, so a number you deleted is refilled first; otherwise it continues after the highest). The original is never
modified, and the
folder is git-ignored. Keeping outputs in one place means they are never anonymized twice: anything inside that folder,
any file named `candidateN`, and any file whose name ends in `__` is skipped. Each run starts clean: before it saves anything, every `.docx` and `.xlsx` file inside the anonymized files folder, subfolders included, is
deleted (the resumes and workbooks an earlier run saved, plus any leftover `candidateN.pptx`), so numbering starts again at 1 and
an older run can never mix with the new one. Nothing else is touched: the subfolders themselves stay, as do other file types, Office lock files
(`~$...`) and anything outside that folder. A dry run deletes too, `--in-place` never does (it has no anonymized folder), and a folder
chosen with `-o` only loses its own `candidateN` copies. As a safety net nothing more is deleted if an input file is inside the
anonymized folder. In the GUI this happens when a session saves its first file (opening the page deletes nothing) and on every
click of "Anonymize input folder"; the same session then adds to its files. Use `--keep-old` to keep the earlier files. Because the new names carry no original file name, the console summary and the GUI
table show which candidate came from which source (nothing is written to disk about it).
**No duplicates.** Before a new `candidateN` is saved it is compared with the ones already in the folder: same file type,
size within 5%, and the same first five real sentences (labels like `[PERSON 1]` and short headings are ignored, and
only the start of each file is read). A match **replaces** the saved file and keeps its number, so re-running the same
document, or an updated copy of it, never piles up. Files with fewer than three real sentences are never matched, and
linked candidates (see below) keep the number their link gave them. Workbooks are replaced by name instead.

**What type you get.**

| You give it | You get | Why |
|-------------|---------|-----|
| `.docx` | `candidateN.docx` | edited in place, formatting kept; revisions, comments, author and properties scrubbed |
| `.pptx` | `candidateN.pptx` | edited in place, formatting kept |
| `.xlsx` | `anonymized_<original name>.xlsx` | edited in place at the XML level: every sheet (hidden ones too), formatting, formulas, charts and pivots kept |
| `.pdf` | `candidateN.docx` | a **new** Word file built only from the anonymized text |
| `.txt`, `.md` | `candidateN.docx` | a new Word file, one paragraph per line |

Workbooks are the exception: they are saved as `anonymized_<original name>.xlsx` (for example
`anonymized_FY27Q3_AMER_ASE_Scores_TEST_DATA.xlsx`) instead of getting a candidate number, so a roster stays recognisable.
The original name is kept as is (workbooks are score sheets, so the name is not scrubbed). These workbooks are updated
under the same name, so run the tool again whenever one changes: its `anonymized_<name>.xlsx` is replaced with a fresh
anonymization (the original is never touched). Only two different sources that share a name in one run get ` (2)`. In the GUI, every click on "Anonymize input folder" is a new run: the session forgets its files, links and numbers, clears the old resume copies, redoes everything in the folder as it is now, and rewrites the same `anonymized_<name>.xlsx` for each workbook (your allow/anonymize decisions for the session are kept). Uploading files by hand adds to the session instead; an updated workbook uploaded again replaces its earlier entry, and an identical file is skipped.
Anything named `anonymized_*` is treated as an output and skipped.

Every detected value is replaced by a numbered label (`[PERSON 1]`, `[EMAIL 1]`, `[PHONE 1]`, `[LINKEDIN 1]`). The same person (or email, phone number, link) gets the same number everywhere in that file, so you can still tell who is who; each file starts again at 1 and nothing is remembered between files. Names tied to a candidate keep `[CANDIDATE N]` (and recruiters `[RECRUITER N]`). For PDFs and text files
the original file is never edited: the text is extracted, anonymized, and written into a fresh document, so nothing of
the original (hidden text layers, old revisions, metadata, XMP, annotations, links, embedded files, images) can be
recovered from the result. PDF conversion is text-only: images, tables-as-grid, columns and exact layout are
simplified to paragraphs in reading order (the report notes what was not carried over).

**Linking a resume to its spreadsheet rows.** If one run (or one GUI session) holds a spreadsheet and other files, a
candidate whose exact name appears in both is linked: the resume is saved as `candidateN` and that name reads
`[CANDIDATE N]` in the resume text and in the spreadsheet, so you can line the anonymized files up again. "Exact" means the
same words in the same order, ignoring case, accents and separators (`Jane_Doe.pdf` matches `Jane Doe`; `Doe, Jane` or
`Jane M. Doe` do not), with at least two words. A resume's own name is its filename or the first full name in its body, so
people it merely mentions are not linked to it; a name that fits two resumes is not linked at all. The name-to-number
table exists only in memory for the run or session: nothing is saved, so the link cannot be looked up later, only read
off the matching numbers. Generic filename words (`resume`, `cv`) are ignored when matching, so `Jane_Doe_resume.pdf` is
Jane Doe, and they are kept on the output: `candidate1_resume.docx` (PDFs still come out as Word files). A bare first or
last name is resolved by where it sits: in a spreadsheet, "Jane" in a note on the row of the linked Jane Doe is
`[CANDIDATE 1]`, while "Jane" on the row of a linked Jane Dough is `[CANDIDATE 2]` (the two are told apart by full name);
in a linked resume, a bare "Jane" is that resume's candidate. Put the resumes and the workbook in the same run or session (in the GUI the order of upload
does not matter; linked files show a **linked** tag). Turn it off with `--no-link`.

**Spreadsheet-only candidates and recruiters.** In a workbook, a column headed `Full name`, `Candidate`, `Candidate name`,
`Applicant` or `Applicant name` lists candidates and a column headed `Recruiter` lists recruiters; every cell under
those headers is anonymized as a whole name (even one the detector would not recognise). A candidate with no resume still
gets a number of their own, `[CANDIDATE N]`, and a recruiter becomes `[RECRUITER N]`: the same person is the same number
in every workbook of the run, and a bare first name on a candidate's row follows that row. Numbers of resume-less
candidates are not saved anywhere, so they can differ on a later run (a resume-linked candidate keeps the number in its
`candidateN` file name), and no resume is ever saved under a number a spreadsheet candidate already uses.

Open it from the GUI (**Open anonymized files folder** at the top, or **show in folder** on a file), or run the CLI with
`--open`. Use `-o DIR` to save elsewhere, or `--in-place` to save next to each original. (`PII_ANONYMIZER_OUT` in `.env` changes the default.)

**No logs, no reports.** The only things this tool saves are the anonymized copies and your allowlist. It writes no
report, log or history of what it removed. A run prints, on screen only, each finding's type and location (such as
`page 2`, `slide 3 notes`, `Roster!B2`, `metadata: author`) and the detector that fired, but **not the original value**
unless you pass `--show-values`. The GUI shows values on screen so you can review them; they live in memory and in a
private temporary folder that is deleted when you clear the session, close the tab or quit the server.

| Flag | Effect |
|------|--------|
| `-o, --output-dir DIR` | write the `candidateN` copies into DIR (default: the `anonymized files` folder) |
| `--open` | open the output folder in Finder/Explorer when finished |
| `--in-place` | write each candidate copy next to its original instead |
| `--dry-run` | detect and summarize on screen; write no anonymized files |
| `--show-values` | also print the original values that were removed (off by default) |
| `--no-ner` | skip spaCy (faster; names via dictionary and context rules only) |
| `--aggressive-names` | trust every NER hit; treat mid-sentence capitalized ambiguous names as names |
| `--allowlist FILE` | extra rules file (see below); repeatable |
| `--no-link` | do not link resumes to spreadsheets by name (see above) |
| `--keep-old` | do not delete the earlier `.docx` / `.xlsx` files from the anonymized files folder first |
| `--no-exclusions` | also anonymize schools, companies, places and organization-looking names |
| `-q, --quiet` | per-file totals only |

## What gets anonymized

Labels are numbered per file: `[PERSON n]`, `[EMAIL n]`, `[PHONE n]`, `[LINKEDIN n]` (`[CANDIDATE n]` / `[RECRUITER n]` for linked names).

| Category | Examples |
|----------|----------|
| Email | `jane.doe@acme.com`, `jane [at] acme [dot] com`, `mailto:` link targets |
| Phone | `(555) 123-4567`, `+44 20 7946 0958`, `1-800-555-0199`, `555-1234`, `5551234567`, `... ext. 89` |
| LinkedIn | `linkedin.com/in/...`, `/pub/`, `/company/`, `lnkd.in/...`, `LinkedIn: handle`, bare `in/handle` |
| Names | international first/last names, NER hits, names after `Dear`/`Hi`/`Name:`/`From:`/sign-offs |

**Where in each format:** docx body, tables, headers/footers, footnotes, comments, tracked changes, text boxes,
hyperlink targets, alt text, author/properties. pptx slides, notes, layouts/masters, tables, SmartArt, chart text,
comments, hyperlink targets, author/properties. PDF page text (converted to a clean `.docx`; links, annotations, form fields, bookmarks and metadata are not carried over).

### How names are found (tuned for recall)

1. Dictionary: about 400k international first names and surnames (built from the `names-dataset` package).
2. spaCy NER (`en_core_web_md` plus multilingual `xx_ent_wiki_sm`), trusted when corroborated.
3. Context cues: tokens after `Dear`, `Hi`, `Mr`, `Dr`, `Name:`, `From:`, `Attendees:` lists, `Best regards,`.
4. Document learning: once a name is found (or appears in an email address / LinkedIn handle), every later
   occurrence in the same file is anonymized too.
5. **Chaining:** if a name is anonymized and the next word is capitalized, that word is anonymized too (and the
   capitalized word just before it, within a sentence). Middle initials and particles (`van der`, `al-`) are kept
   with the name.

Common words that are also names (`Will`, `Mark`, `Bill`, `Baker`) are only anonymized with a second signal, such as
sitting next to another name. Words like `Cisco`, `Webex`, job titles and section headings are on a never-a-name list.

## Schools, companies, places and your own rules

Capitalized names of organizations are not people, so they are **kept** (not anonymized) and listed in the report as
`kept` with the reason. A candidate name is held back when it:

- matches an offline list of about 21,000 schools (US IPEDS, world universities from the Hipo list), well-known
  companies and brands (Wikidata), or about 12,000 multi-word places (countries, regions, cities).
- is a one-word place (30,000 countries, states and cities) **with location context**: `in Austin`, `Charlotte, NC`,
  `City: Raleigh`. A bare `Jordan` or `Austin Powers` is still treated as a person.
- is a street address (`123 Martin Luther King Jr Blvd`), anchored on the house number.
- looks like an organization: `Eastern Carolina University`, `University of Texas at Austin`, `Acme Inc`,
  `Bank of America`, `Penn State`. A later bare `Eastern Carolina` in the same file is held back too.
- was tagged by the language model as a place, organization or product. A full first+last dictionary name
  (`Olusegun Adeyemi`) or a name learned from the document is never lost to a model guess; a lone dictionary word
  loses to it when the model calls it a place, or an organization in a text about schooling (degree, GPA ...).

Strong evidence always wins: names after `Dear`, `Name:`, sign-offs, and the text of anything you chose to anonymize in the current GUI session.

Your own rules live in a plain text file, `~/.pii-anonymizer/allowlist.txt` (or `$PII_ANONYMIZER_RULES`, or pass
`--allowlist FILE`):

```text
# one phrase per line = never anonymize (ignores case, accents, punctuation)
Eastern Carolina University
Kate Spade
```

The file is an allowlist only: text that must be anonymized is never written to it (that would store the PII itself),
so `!phrase` lines are ignored.

The bundled lists are rebuilt with `.venv/bin/python scripts/build_exclusion_lists.py` (needs internet once;
add `schools`, `brands` or `places` to rebuild only one). Sources: IPEDS (public domain), Hipo university list (MIT),
Wikidata (CC0), pycountry/ISO 3166, GeoNames cities15000 (CC BY 4.0, geonames.org). Coverage of brands is partial (well-known ones only); add the rest to your allowlist.

## Tuning

Expect some false positives (that is the point of "sensitive"). To adjust:

- **Too much anonymized?** Add the phrase to your allowlist (or press *Keep* in the GUI), add words to `NOT_NAMES` in `src/pii_anonymizer/detectors/names.py`, or run with `--no-ner`.
- **Names missed?** Try `--aggressive-names`; add cues to `GREET_RE`/`LABEL_RE`; or rebuild the name lists with a
  higher `FIRST_RANK_CUTOFF`/`LAST_RANK_CUTOFF` in `scripts/build_name_lists.py` (more names, more noise).
- **Rebuild the lists:** `.venv/bin/python scripts/build_name_lists.py` (needs the dev extras).
- Always spot-check results for sensitive use. Best effort is not a guarantee.

## Limits

- No OCR: scanned PDFs have no text to convert, and images are dropped from converted PDFs (the report says so for image-only pages).
- PDF-to-Word keeps text only; for a layout-faithful copy use the original, which is not anonymized.
- Legacy `.ppt`/`.doc`/`.xls` and macro-enabled `.xlsm`/`.xlsb` are skipped with a message; convert them to `.pptx`/`.docx`/`.xlsx` first.
- **Excel details.** Covered: cell text (including rich text and phonetic hints), numbers typed as phone numbers (the cell becomes text like `[PHONE]`), string literals inside formulas (the rest of a formula is never touched, so it stays valid), formula results, notes and threaded comments with their authors, headers/footers, hyperlinks and their targets, data-validation messages, table column names, pivot caches, chart and drawing text, document properties. Sheet names that look like PII are renamed to `ANONYMIZED-NAME` (legal, unique, max 31 characters) and every formula, defined name, chart and pivot that pointed at them is updated. A value repeated in many cells is reported once (`Sheet1!B3 (+499 more cells)`) but anonymized everywhere. Not scanned (the report says so): images, embedded objects, data-connection strings. Only the `Full name`/`Candidate` and `Recruiter` columns are treated as whole-column name rules (see above); everything else is detected per cell.
- Embedded workbooks/objects are not scanned (reported as a note).
- The output filename keeps the original name, so a name in a filename is not anonymized.
- Uncased scripts (Chinese, Arabic ...) are only caught via the dictionary or NER, not capitalization rules.

## Test

```bash
.venv/bin/python -m pytest -q
```

Fixtures contain fake PII only. Round-trip tests re-open each anonymized file and assert the fake strings are gone,
that originals are byte-identical, that candidate files are never anonymized again, and that no network is used.
