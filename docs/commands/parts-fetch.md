# `parts-fetch`

### Datasheets through an ordered source chain — `fluxplace parts-fetch [MPN ...] [--spec S] [--constraints C] [--mpn-map M] [--datasheets D] [--refresh] [--verbose] [--json]`

For each MPN (or every spec part without a datasheet on disk) the chain runs until one candidate is a VALID file. Every attempt is
recorded with its source, URL and outcome, so a failure names what was tried. A source is asked only when the ones before it did not serve
the part: `--json` and `--verbose` list the sources that were reached, not all of them.

Several parts are looked up at once, but a host gets one request at a time, at most 2 a second (element14 and jlcsearch 1,
DigiKey 4, Mouser one per 2.1 s).

| # | source | notes |
|---|---|---|
| 0 | local | a catalog / family sheet already in the datasheet dir (same manufacturer prefix) whose text carries the part number: reused, nothing downloaded |
| 1 | distributor APIs | the datasheet URL DigiKey / Mouser return (also for the packaging variant of the MPN: Mouser often lists the URL only on the base MPN); TI redirect pages are unwrapped |
| 2 | element14 / Farnell | product API, needs `ELEMENT14_API_KEY` (free); without one it is recorded as skipped, but only for a part that sources 0 and 1 did not serve |
| 3 | LCSC / JLCPCB | `jlcsearch` + JLCPCB's part-detail endpoint give the LCSC code and its PDF link (`wmsc.lcsc.com` / `datasheet.lcsc.com`) |
| 4 | manufacturer | `MFR_TEMPLATES` in `dsfetch.py`: only hosts measured to serve plain clients (TI's `ti.com/lit/ds/symlink`) |
| 5 | Nexar | metered lookups, so last |

Validation (`dsfetch.validate_pdf`): `%PDF` header, >= 8 KB, `pdftotext` text, and the MPN or its base code (up to 3 packaging characters
dropped) in the text -> `part`. Only the series prefix -> `series` (kept only when nothing better exists, flagged `level: series` in
`datasheets.json`). Neither -> rejected with the reason ("wrong or generic document"). A valid file on disk is never fetched again; a
MPN that nobody has is not asked for again for 24 h (`--refresh` forces). That holds only when every source gave a real answer: after a
block, a throttle, a server error or a timeout (401, 403, 408, 425, 429, 5xx) the next run asks again, except Nexar: its lookups are metered,
so its own answer holds for 24 h in any case. Candidate files for `parts-todo` alternatives go to `<datasheets>/_candidates/`.

Conduct: plain HTTP with an honest user agent through `redact.urlopen`; no browser impersonation, cookies or CAPTCHA handling. A 403 /
bot challenge is recorded as the outcome and the chain moves on; a manufacturer file you fetch by hand is adopted with the same checks.
Exit 1 when any MPN could not be fetched.
