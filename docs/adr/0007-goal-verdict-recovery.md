# ADR 0007: Recovering from a rejected finish claim

- Status: accepted
- Date: 2026-12-11

## Context

ADR 0004 checks a `finish` claim against a `GoalCheck` written in advance, but a `not_met`
verdict ended the run: a model that answered one step too early (on the catalog instead of the
product page, or with a value read from the wrong place) had no chance to correct itself, even
when it had steps left. ADR 0004 listed feeding the verdict back as a later recovery strategy.

## Decisions

### 1. A `not_met` claim is a failed step, bounded by `max_goal_retries`

When the model returns `finish` and the run has a check, the loop verifies the claim on the page
the model finished on (unchanged from ADR 0004). If the verdict is `not_met` and a retry is left,
the claim is recorded as a `StepRecord` with `error` set ("finish claim rejected by the goal
check: 3 of 5 criteria not met") and `goal_check` holding the full `GoalVerdict`, and the loop
continues on the same page. Otherwise the run ends as before, with the claim's verdict.

`BROWSER_AGENT_MAX_GOAL_RETRIES` (default 1, 0 to 10) bounds how many claims per run may be sent
back. 0 is the old behaviour: the first claim is final and its step is not marked failed. One
retry is the default because the common mistake is answering one step early; more retries mostly
let a model that does not understand the goal guess repeatedly.

`StepRecord.goal_check` is set on every finish step of a checked run, accepted or not, so each
claim carries its own per-criterion results (criterion = what was expected, `detail` = what was
observed). `StepRecord.rejected_finish`, `AgentRun.rejected_finishes` and
`DecisionContext.rejected_finish` name the rejected claims. The trace needs no new code: a
`TracedStep` is a `StepRecord`, so `run.json` gets `goal_check` per step; the field is optional,
so traces written before it still load and `format_version` stays 1.

### 2. A claim is only sent back if the run can go on

The retry is skipped, and the claim is final, when the claim was made on the last allowed step,
or when recording one more failed step would reach the consecutive-failure limit. Otherwise the
run would end right after the rejection as `step_budget_exhausted` or `too_many_failures`, which
hides that the model did claim an answer. Ending as `finished` with a `not_met` verdict says what
happened.

### 3. A rejected claim counts toward the consecutive-failure limit

It is a failed step like an invalid answer or a refused action, and `record` treats every failed
step the same way, with no special case. The failure limit exists to stop a model that is stuck;
a rejected claim followed by two invalid answers is stuck. The goal-retry budget separately bounds
how many claims can be rejected. With the defaults (1 retry, 3 failures) a rejection is always sent
back unless two failed steps came right before it, and a rejected claim followed by two more
failed steps in a row ends the run.

If the run ends without an accepted claim after a rejection (failure limit, step budget,
`needs_human`, `model_error`), its verdict is the last rejected claim's verdict, with its
criteria, and a reason saying how the run ended ("the run ended as too_many_failures after the
finish claim at step 1 was rejected: ..."), instead of the "without a finish claim" verdict.

### 4. `unverifiable` claims are never sent back

`unverifiable` means nothing failed, but something could not be checked: no final observation,
or an expected text missing from a page text that was truncated at the observation limit. The
model cannot fix that. The claim may well be right, and the limit is the observer's, not the
page's. Sending it back would push the model to change a possibly correct answer, or to repeat
the same claim until the budget is spent, and the feedback ("could not be checked") gives it
nothing to act on. The run ends with the `unverifiable` verdict so a person can look at the
trace.

### 5. The model is told what failed, not what was expected

The next context's prompt shows the rejected claim in the step history (answer and data) and a
section after the history:

```text
Your finish claim at step 1 was rejected: the goal is not met yet.
- the final page (http://127.0.0.1:57359/index.html) is not the page the goal needs
- the answer does not mention a fact the goal needs
- data['price'] has a wrong value: got '$1,499'
Keep working on the goal and finish again once the current page shows the result.
```

The section stays in later prompts even when the step has left the history window. Each line is
`CriterionResult.feedback`, written by `verify_goal`: what went wrong and what was observed,
never the expected value. A check is an answer key written in advance (`data['price'] ==
'$1,349'`, `page shows '2 results'`); showing it would let a model copy the expected value into
its next claim without reading the page, and the verdict would then grade the check, not the
agent. Data keys are named because they are part of the answer's shape, not its content. The
full expected-versus-observed results stay in `StepRecord.goal_check` and `run.json` for people.

### 6. A demo scenario that recovers

`price-from-product-page` asks for the current price of the Aero 16 Pro "as shown on its product
page". The catalog shows list prices; the demo site's Aero 16 Pro page now shows a sale price
($1,349, list $1,499), and the catalog says current offers are on each product page. The scripted
solution reads the price from the catalog row and finishes (rejected: wrong page, wrong price),
then, only if the previous step was a rejected claim, opens the product page and finishes with
$1,349 (met). The demo prints the rejected claim and its failed criteria.

## Consequences

- With a real model, a retry costs one more decision and may still fail; the default of 1 keeps
  that bounded. Whether models use the feedback well is unmeasured (no live model run yet).
- Hiding expected values makes some feedback vague ("the final page does not show a text the goal
  needs"); the model has to work out which text from the goal itself.
- The scripted recovery is a fixed replay: it shows the loop and the feedback path, not a model's
  ability to recover.
- `AgentRun.status == "finished"` still means the last claim was made; `goal_met` and
  `rejected_finishes` say whether and after how many rejections it held.
