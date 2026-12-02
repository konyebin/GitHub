# CSAP Candidate Tracker

A local, dark-theme (Cisco blue) Streamlit app for tracking hire / standby / no-hire decisions from the
`FY27Q3_AMER_ASE_Scores - 1sheet.xlsx` workbook, assigning employee numbers to hires, and saving everything
back to a colour-coded Excel file.

## Run on a Mac

```bash
cd candidate-tracker
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py
```

On the first screen the app lists the `.xlsx` files in your OneDrive folder
(`~/Library/CloudStorage/OneDrive-Cisco/CSAP LEarning` by default, newest first). Click **Open** on the one you want.
You can type a different folder in the box (it is remembered), set `TRACKER_DATA_DIR`, or upload a file from the sidebar.
Use **Choose another workbook** in the sidebar to switch. Candidates without a status in the workbook start **Unassigned**.

## Tabs

| Tab | What it does |
|-----|--------------|
| All Candidates | Every candidate in one table. Rows are green (Hire), yellow (Standby), red (No Hire). Change status, re-evaluation date and notes inline. |
| Board | One column per status (plus Unassigned). Move a candidate with the buttons on their card. |
| Employee Numbers | Hires only. Type or paste an employee number. Duplicates are flagged. Numbers are kept if a candidate leaves Hire. |
| Insights & Log | Decision split, score distribution, section averages, standby re-evaluation queue, and the audit log. |

## Saving

* **Save to Excel** writes `<uploaded name>_tracked.xlsx` into the same folder as `app.py`.
* **Download .xlsx** gives the same file through the browser.
* The workbook has the sheets All Candidates, By Status, Employee Numbers, Audit Log and Summary, with the same
  green / yellow / red scheme as the UI.
* Every change is also autosaved to `tracker_state.json` next to `app.py`, so a browser refresh or re-upload keeps
  your decisions (matched by candidate name).

## Scoring, score bands and review flags

Scores are recomputed from the competency columns (4 items per section, max 4 each): Interview, Role Play and
Presentation are each out of 16, total out of 48.

Every candidate gets a **score band** from the overall percentage (sliders in the sidebar):

* Hire: 85% and up
* Maybe: 70% to just under 85% (maps to Standby for "Apply suggestions")
* No Hire: below 70%

A decision that disagrees with its band is flagged **Needs review**:

| Decision | Score band | Flag |
|----------|------------|------|
| Hire | No Hire range | High |
| Hire | Maybe range | Review |
| No Hire | Hire range | High |
| No Hire | Maybe range | Review |
| Standby | Hire or No Hire range | Review |
| Hire or No Hire | Incomplete scores | Review |

Flags show in the All Candidates table, on Board cards (orange outline), in the banner above the tabs, in the
Insights tab (including a score-vs-decision chart), and on the "Needs Review" sheet of the saved workbook. Adding a
note to the candidate marks the flag as "(note added)". Rows named `Example ...` are hidden unless you switch them on.

## Privacy

### Notes columns

The workbook has a `Comments/Notes` column after each section's Recommendation. In the All Candidates table each
section score is followed by its comment, and the three groups are shaded blue (Interview), violet (Role Play) and
teal (Presentation). Turn on **Show individual scores** to add the four item scores behind each section total, headed
with the competency names from the workbook. All text is white; each activity cell blends its activity shade with the status colour (green Hire, yellow
Standby, red No Hire), so the activity and the decision are both visible. **Show activities** limits the table to the
chosen activities and **Show comments** hides or shows the comment columns. The Excel export carries the same three columns
at the end. The editable decision-notes column was removed from the dashboard.

### Files tab (cloud)

With `TRACKER_STORE_DIR` set, a **Files** tab lets you browse the storage folders (the root, `workbooks`, `history`),
download any file, open a workbook as the dashboard, save new files into the chosen folder and delete files in
`workbooks` (and old `_tracked.xlsx` copies). The state file, the saved workbook and the access log cannot be deleted
from the tab.

### Archive and restore

**Download archive (.zip)** in the sidebar bundles three things so they always travel together: the colour-coded
Excel report, `tracker_state.json` (decisions, employee numbers, notes, audit log, score bands) and the source
workbook, plus a `manifest.json`. Upload that zip in the same uploader and click **Restore archive** to bring the
dashboard back exactly as it was. **Save to Excel** also writes `<name>_tracked.json` next to the `.xlsx`.

### Version history and access log (cloud)

With `TRACKER_STORE_DIR` set, every change (a status move, employee number, note, score-band change or workbook
replacement) is saved as a version under `history/`, with who made it, when, and a one-line description. The
Insights & Log tab lists the versions and can restore any of them; a restore is itself recorded as a new version.
The audit log is never rewound. Up to 500 versions are kept.

Each visit is appended to `access_log.jsonl` (time, user, forwarded IP) and summarised on the same tab. The user comes
from a request header added by the sign-in layer (`x-forwarded-email`, `x-forwarded-user` and similar are tried
automatically). If the SSO layer uses a different header, set `TRACKER_USER_HEADER` to its name. Until a header is
found, visits are recorded as "unknown" and the tab lists the header names it received so the right one can be found.

### Saved dashboard (cloud)

An up-to-date colour-coded copy (`<workbook>_tracked.xlsx`) is rewritten on the volume automatically after every
change, so nothing needs saving by hand.

Set `TRACKER_STORE_DIR` (the OpenShift manifest sets it to `/data`, a persistent volume) and the app keeps the
uploaded workbook, decisions, audit log and exports there. The saved workbook loads on every visit. The first
upload is saved automatically. Later uploads that differ from the saved file ask whether to replace it. Without
`TRACKER_STORE_DIR` the app behaves as before.

To keep a library of workbooks on the volume, copy them into `/data/workbooks` (for example
`oc cp my.xlsx <pod>:/data/workbooks/`). The folder list on the landing screen and under "Choose another workbook"
shows them, and opening a different one asks whether to make it the saved dashboard.

Candidate data stays on your machine. `tracker_state.json` and `*_tracked.xlsx` are git-ignored.
`samples/FY27Q3_AMER_ASE_Scores_TEST_DATA.xlsx` contains fictional names only (`python tests/make_demo.py` regenerates it).

## Test resumes

`samples/resumes/` holds 10 fictional resumes (.docx) for candidates in the test workbook, with strength loosely following
their scores. Regenerate with `pip install python-docx && python tests/make_resumes.py`.

## Tests

```bash
pip install pytest && python -m pytest tests -q
```


## Assessor form exports

Besides the scores sheet, the dashboard reads an assessor form export (one row per entry). It looks for
`Choose the candidate interviewed`, `Choose your Activity (Track)` and `Completion time`, then for each activity its
`<Activity> Comments`, `Hiring recommendation ... - <Activity>`, `If Stand-by Candidate provide Comments` and the four
competency scores. Every candidate should have one entry per activity: missing entries are reported in a banner and in
the Entry check column, and when an activity was entered more than once the entry with the latest completion time is used.
Run `python check_workbook.py <file>` to see which columns were recognised before uploading.

If the headings are not recognised, the dashboard shows a column picker (sheet, heading row, candidate, activity and
completion time columns, and what each activity answer means). The choice is remembered for that workbook. For any form
export, the sidebar button **Download as ASE scores sheet** writes the latest entry per candidate and activity into the
FY27Q3 ASE scores layout (scores in the four competency columns per activity, totals as formulas).

## Batches and the shared folder

Every workbook in the library folder is loaded on the dashboard at startup, so the data is there on every refresh and for every
person who opens the URL. On OpenShift the library is `/data/workbooks` on the persistent volume (`TRACKER_DATA_DIR`); locally it is
`candidate-tracker/batches`. Uploading from the sidebar saves the file there, and so does saving a file into that folder from
the Files tab or with `oc cp` / `oc rsync`.

The start of each file name is read as the batch date: `December 10 - ...`, `Dec 10th`, `12_10 - ...`, `12-10-2026`,
`2026-12-10`, `anonymized_10_7 - ...`. Only the part before the first ` - ` is searched, so `Day(1-18)` is never taken as a date.
Without a year, the current year is used (or the previous one if that would be more than two months ahead). Each candidate row
has a `Batch` column, the sidebar's **Batches shown** limits every tab to the batches you pick, and the **Batches** tab lists the
workbooks and lets you correct a date by typing it in any format (`12/10`, `December 10`). If a candidate name appears in
several batches, the earliest keeps the plain name and the others get their batch date added, so each batch keeps its own decisions.
