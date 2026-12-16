# ADR 0010: A changed-layout scenario without a timer

- Status: accepted
- Date: 2026-12-16

## Context

Element ids are stamped on live DOM nodes and never reused (ADR 0001), so an id of a node the page
has since replaced should fail instead of hitting whatever took its place. Unit and action tests
covered the refusal, but no scenario showed a whole run meeting it and recovering.

## Decisions

### 1. The page redraws because of an action, not a timer

`stock-list.html` draws a table; ticking "In stock only" replaces it with cards that have new
buttons, new labels and another order. The obvious alternative, a script that redraws the list
some time after loading, needs the first observation to happen before the timer and the click after
it. A scripted model answers instantly, so the outcome would depend on how busy the machine is.

### 2. The scripted mistake is an id from an earlier turn

The script notes the button's id before it ticks the filter and clicks it afterwards. Nothing in
the decision protocol prevents a model from doing this: the step history shown in the prompt holds
older ids. The other way to get there, a page that changes while the model is deciding, is covered
by a test with a model double that changes the page inside `decide`, so it needs no timing either.

### 3. The goal check rules out a wrong click

The page lists every laptop whose specs were opened. The check requires "Opened (1): Lumen 15
Studio", so a run that clicked another laptop's button on the way would not be met. The recovery
step also raises unless the previous failure was `element_not_found`.

### 4. The demo prints failed steps

Rejected claims were printed, other failed steps only went to the log. Both are shown now, because
this scenario's point is the failure.

## Consequences

- The recovery is written into the script. It shows that the loop gives a model what it needs (a
  typed failure, a fresh observation, the reminder to revise the plan), not that a model uses it.
- A page that keeps its nodes and changes only their text is not covered: the id stays valid and
  the click goes through. The observation after the click shows the new label.
