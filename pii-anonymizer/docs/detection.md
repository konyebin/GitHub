# Detection notes

## Pipeline

```
text unit -> regex (LINKEDIN, EMAIL, PHONE) -> names (blocked from regex hits) -> merge -> placeholders
```

A *unit* is one paragraph, PDF text block, text line, or metadata field. Before anonymizing a file the engine makes a first
pass over all units to learn names (from dictionary hits, cue words, email addresses and LinkedIn handles), then a
second pass anonymizes, so a surname seen once is removed everywhere in that file.

## Name signals

| Signal | Detector tag | Notes |
|--------|--------------|-------|
| Dictionary | `dict` | capitalized token in the international first/last name lists, length 3+ |
| NER | `ner` | spaCy PERSON; trusted only if a dictionary word is inside or both models agree (or `--aggressive-names`) |
| Cue | `cue` | up to 3 capitalized tokens after greetings, titles, labels, sign-offs; lists after `Attendees:` |
| Known | `known` | name learned elsewhere in the same file |
| Pair | `pair` | ambiguous word (`Mark`, `Baker`, SHOUTED tokens) next to another name word |
| Chain | `chain` | capitalized word after a detected name, and before it within a sentence |
| Particle | `particle` | `van`, `der`, `de`, `al`, ... joining name words |

The detector shown for each finding says which signals fired, e.g. `name:chain+dict`.

## Exclusions (what is *not* anonymized)

`policy.py` builds a list of "held" ranges per text unit: user allowlist, bundled phrase lists (`schools.txt`,
`brands.txt`, `places.txt`, multi-word only), organization shapes (`X University`, `University of X`, `X Inc`, ...),
short forms of orgs seen earlier in the file, and spaCy ORG/FAC/GPE/LOC/PRODUCT entities that the PERSON model does not
also claim. Held ranges are passed to `find_names` as `blocked`, so their words are neither detected nor learned.

`Engine._detect` then re-runs `find_names` without the holds to find out what *would* have been anonymized; those
spans are returned as `Omission`s and appear on screen as status `kept` with a reason (`school-list`, `brand-list`,
`place-list`, `org-pattern`, `ner-organization`, `allowlist`). Spans with a `cue`, or (for the model-only veto) a
`dict`/`known` signal, are restored. Session-only "anonymize" choices beat every hold.

## Stop lists

- `NOT_NAMES`: never a name on its own (brands, job titles, headings, days, months, form labels).
- `NO_CHAIN`: never pulled in by chaining (stop words, cue words, `NOT_NAMES`).
- `data/ambiguous.txt`: names that are also common words; need a second signal.

## Tuning cheat sheet

- False positive on a recurring word: add it to `NOT_NAMES`.
- Missed name format: add a cue to `GREET_RE` / `LABEL_RE` / `CLOSING_RE`.
- Missed rare names: lower precision with `--aggressive-names`, or raise the rank cutoffs in
  `scripts/build_name_lists.py` and rebuild.
