# Changelog

## 1.0.0 (not released yet)

The first release. No tag exists, and the package version is still 0.1.0.

### What works

Checked by the test suite on Windows and in CI on Ubuntu (Python 3.12 and 3.14), in real headless Chromium
against the local demo site, with scripted decisions.

- **Observation**: the visible text and interactive elements of a page, each with an id that fails when the page
  has changed instead of pointing at something else. Password and similar values are masked in the page.
- **Actions**: click, fill, select, check, scroll, submit, press, navigate, go back and a bounded wait. New tabs
  are followed. A refused action is reported to the model with its cause.
- **Verification**: after each action, what changed on the page, HTTP errors and the text of dialogs.
- **The loop**: one decision at a time, with limits on steps, consecutive failures and repeated steps. The model can
  write a plan and revise it.
- **Goal checks**: facts about the final page and the answer, written in advance. A claim that fails them is sent
  back to the model within a budget, without telling it the expected value.
- **Stops for a person**: sign-in forms, CAPTCHAs, and password, one-time-code or card fields. `run --headed` asks
  the person and continues the same run.
- **Demo**: ten goals that must be met and two runs that must stop, on a local site, with the same steps on every run.
- **Traces**: `run.json` with a screenshot per step, also for crashed and interrupted runs, and an HTML report.
- **Commands**: `run` for any goal and start page, and `trace`.
- **Pinned versions**: `constraints.txt` holds the versions the checks last passed with, and CI installs them.

### Unverified

- No live model has run. How well one plans, picks elements, uses the feedback or fits its answers to the decision
  schema is unknown.
- The OpenAI-compatible provider has only talked to mocked and scripted servers.
- No goal has been run on a public website.
- The hand-off in `run --headed` has been tested with scripted input, never by a person at a window.

### Known limits

- Only the main frame is read: no iframes and no shadow DOM.
- The sign-in rule is a visible password field. It also stops at sign-up forms and at a sign-in box in a page
  header, and it misses sign-ins that ask for the user name first.
- `confirm` dialogs are always dismissed, so a goal that needs one accepted cannot be reached.
- Goal checks compare text literally and do not judge a free-form answer.
- The model reads text only; screenshots go to the trace, not to the model.
- No downloads, no uploads, and no choice between open tabs.
- No Docker image yet.

The full list is in [PROJECT_STATUS.md](PROJECT_STATUS.md).
