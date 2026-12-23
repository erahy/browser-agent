# ADR 0016: A trace as one HTML file

- Status: accepted
- Date: 2026-12-23
- Extends: ADR 0005 (run traces)

## Context

A trace is a `run.json` and a folder of PNGs. Following a run means reading JSON next to an image viewer
and matching step numbers by hand, which is slow for the runs that matter most: the failed ones.

## Decisions

1. **`python -m browser_agent trace FOLDER` writes `report.html` next to `run.json`** and prints its
   path. It reads only the trace, so it works for any earlier run, without a model or a browser. Runs do
   not write it themselves: `run.json` stays the record, and the report can always be made again.
2. **One file that needs nothing else.** Screenshots are embedded as data URIs, so the file can be moved
   or attached to an issue. It is about a third larger than its screenshots.
3. **Everything in a trace is untrusted.** Goals, reasons, page text and URLs come from web pages and a
   model. Every text goes through one escaping function; URLs are shown as text, not links (a
   `javascript:` URL would otherwise be one click away). The page has no script, and a content security
   policy (`default-src 'none'`) blocks scripts and requests even if an escape were missed.
4. **Only files directly in the trace folder are embedded.** A `run.json` from someone else could
   otherwise name `../../something` and pull a private file into a report that is then shared.
5. **An unverified claim is called one.** A finished run without a goal check says so, as `run` does.
6. **No template engine.** The page is a few functions over the pydantic models; a dependency would
   replace one small module.

Considered: a local web server with a run list (more to build and secure, and nothing to attach), and
Playwright's own trace viewer (it shows browser calls, not the agent's decisions, plan or goal checks).

## Consequences

- Text that `run.json` does not mask is in the report too: the plan, reasons and the typed text of
  ordinary fields, and whatever the screenshots show. Read a report before sharing it.
- There is no list of runs, filter or comparison; one report is one run.
- Tests cover hostile text in every field, file names outside the folder, a crashed run and a version 1
  trace, and load the report of a real run in Chromium to check that every screenshot shows and nothing
  is requested.
