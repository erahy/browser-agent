# ADR 0015: Follow the tab an action opens

- Status: accepted
- Date: 2026-12-20
- Amends: ADR 0002 (its limit that new tabs are not followed)

## Context

A link with `target="_blank"` opened a tab that nobody looked at. The click was reported as a success
with no visible change, so the model saw the same page again and had no action that could reach the
new one. Product lists and search results open links this way all the time.

## Decisions

1. **The session has one current page, and it moves to the tab an action opened.** The model is not
   given a list of tabs or an action to switch between them: one page at a time is what the
   observation, the goal checks and the hand-off rules are built on, and all of them now apply to the
   new tab unchanged. A sign-in form or a CAPTCHA in a new tab stops the run as before.
2. **`go_back` at the start of a tab's history closes the tab**, and the page it was opened from is
   current again, not reloaded, with its element ids still valid. The only tab is never closed. A tab
   that closes itself has the same effect.
3. **The result says so.** `ActionResult.tab` is `opened`, `closed` or null, and the step's changes tell
   the model in words that it is in a new tab and that `go_back` returns.
4. **A tab on its way is recognised by its navigation request, not by a delay.** Playwright reports a tab
   when its first response arrives, 1.5 s after the click on a server that takes 1.5 s. The request is
   reported before the click returns, without a frame. The executor waits for the tab only after
   seeing one, so actions that open nothing take no longer than before.
5. **Only actions on elements and key presses can move the session.** A tab that appears during a wait, a
   scroll or a navigation was opened by the page on its own, and is left alone.
6. Failures follow ADR 0002: a tab that cannot load is an `ActionNavigationError` and one that does not
   answer in time an `ActionTimeoutError`, with the session still on the old page. A tab that answered
   but does not finish loading is already current when the timeout is raised.

## Consequences

- If one action opens several tabs, the last one reported is followed. The others stay open and unused,
  like tabs that failed to load or that a page opened by itself, until the session ends.
- A page that opens an advertisement on click takes the agent there. It can see that and go back.
- A script that opens a tab later than the moment the executor gives handlers to run is not noticed.
- A link that downloads a file leaves the session on its page; the download itself is not handled.
- `ActionResult.tab` is an optional addition to `run.json`, so its `format_version` stays 2.
- Tested with real Chromium on pages served by the tests, and shown by the demo scenario
  `choose-after-comparing-tabs` (added 2026-12-20). Its goal check needs text that the first page loses
  on a reload, so it also proves that `go_back` returned to the page that was left.
