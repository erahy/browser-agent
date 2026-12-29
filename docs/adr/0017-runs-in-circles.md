# ADR 0017: Notice a run that goes in circles

- Status: accepted
- Date: 2026-12-28

## Context

A model that clicks a button without effect, or walks back and forth between two pages, does nothing
wrong step by step: every action succeeds. The consecutive-failure limit therefore never applies, and the
run spends its whole step budget (25 model calls by default) before it ends as `step_budget_exhausted`,
which hides what happened. The history did say "nothing visible changed" after a click without effect,
but nothing pointed out that the same thing had been tried before, and a page cycle showed changes at
every step.

## Decisions

1. **A repeat is the same action on the same page state.** The state is the observation the decision was
   made on (URL, title, text, listed elements with their values) without its random document id, so a page
   that was loaded again is still the same page. One rule covers both a dead button and a cycle of any
   length. Looking only at consecutive actions would miss the cycle; looking only at "no changes" too.
2. **The model is told first.** The step gets `repeat_of`, the history line names the earlier step, and
   the next prompt has a short section asking for something else.
3. **Then the run ends.** After `max_repeated_steps` repeats in a row (default 3, 0 turns the stop off)
   the status is `going_in_circles`. A step that does something new sets the count back to zero. The
   default lets a legitimate refresh be repeated a few times and still saves most of the budget.
4. **Some steps are neither a repeat nor progress.** Failed steps have their own limit. Repeating a wait
   is how a slow page is handled. A scroll that moved the page did something, and the observation does not
   hold the scroll position, so it cannot be compared; a scroll at the end of the page, which moves
   nothing, does count.
5. **A hand-off to a person clears the memory.** The same page can behave differently after a sign-in.
6. **Only digests are kept**, so the text of a masked field is not held in memory by this feature.
7. **Trace format 3**, because older readers do not know the new status. Versions 1 and 2 still load.

## Consequences

- A page whose text differs on every load (a clock, a rotating banner) never counts as the same, so a
  cycle through it still runs to the step budget.
- What an observation cuts off (long text, elements past the limit) is not compared. An action whose only
  effect is there looks like a repeat when it is done again.
- Polling by reloading a page that has not changed ends after three repeats; `wait` with a text is the
  action for that, or a higher limit.
- How a real model reacts to the message is unmeasured; the tests use the scripted model.

## Addendum (2026-12-28): a demo scenario

`stop-repeating-a-dead-button` shows decisions 1 and 2 in the demo. The page `delivery.html` has a button
that does nothing, and says nothing, until a region is chosen. The scripted solution clicks it twice and
changes course only if the loop has marked the second click, so the scenario fails if that stops working.
The demo prints repeated steps next to failed ones. The stop itself (decision 3) stays out of the demo,
because its right outcome is an unmet goal, and is covered by a test on the same page. Script and recovery
are both prepared, so this says nothing about how a real model reacts.

## Addendum (2026-12-29): the stop in the demo

Decision 3 is now shown too: `python -m browser_agent.demo --stops` runs `stop-going-in-circles`, a script
that keeps clicking the same dead button, and expects the run to end as `going_in_circles` (ADR 0011,
addendum of the same date).
