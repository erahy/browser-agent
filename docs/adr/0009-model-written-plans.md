# ADR 0009: Plans written and revised by the decision model

- Status: accepted
- Date: 2026-12-15

## Context

Each decision was made from the goal, the recent steps and the page. Nothing carried the model's
intention from one turn to the next: the history says what was done, not what was meant to come
next. Goals with several parts need that, and the project's requirements ask for task
decomposition, not only a next-action loop.

## Decisions

### 1. The plan travels on the decision, not in a planning call

An `act` decision may carry `plan` (1 to 10 short steps) and `plan_step` (the step the action
works on). The model sends a plan with its first action and again only to replace it. A separate
planning call before the loop was rejected: it costs a request per run, it needs a second schema
and prompt, and the plan would be written by a call that then cannot act on it. `finish` and
`ask_human` carry no plan, because nothing follows them.

### 2. The plan is a note, never a program

The loop stores the plan and shows it back on every turn with the current step marked. It does not
execute it, compare actions with it or judge progress by it. "On step 3" is the model's claim, so
the prompt marks the step it says it is on and never marks steps as done. Whether the goal is met
stays the job of the goal check (ADR 0004).

It follows that a mistake in the bookkeeping does not cost an action: a `plan_step` outside the
plan is ignored with a warning, and an empty `plan` means no plan. A plan of the wrong shape (too
many steps, not a list of strings) is still an invalid answer, like any other field of the wrong
type.

### 3. Revision is the model's choice, with a nudge after a failure

Sending different steps replaces the plan, restarts it at step 1 and raises `revision`; repeating
the same steps changes nothing, because some models echo the whole object every turn. After a
failed step (refused action, invalid answer, rejected claim) the prompt adds that a new plan may be
sent. The loop does not force one: many failures, such as a stale id, do not affect the plan.

### 4. Recorded where it was made

Every version is in the decision of the step that set it, so `run.json` already holds the history.
`AgentRun.plan` and `RunTrace.plan` add the final version and position. The new trace field has a
default, so older traces still load and `format_version` stays 1, as with `goal_check` (ADR 0007).

## Consequences

- A run without a plan gets the same user prompt as before. The system prompt is longer for
  every run.
- Two scripted scenarios send plans; `fix-shipping-form-error` replaces its plan when the form
  reports an error. They show the mechanism. Whether planning helps a real model is not measured,
  because no model server is available on the development machine.
- A successful step can also make a plan wrong (the shipping form's first submit succeeds as an
  action and shows an error). The model has to notice that from the page; there is no nudge.
- Plan text is written to traces as the model sent it. Only `fill` text is masked.
