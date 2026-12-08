# ADR 0004: Goal verification with checks written in advance

- Status: accepted
- Date: 2026-12-08

## Context

ADR 0003 made `finish` a claim: `AgentRun.status == "finished"` means the model said the goal is
met. The project requires the agent to confirm completion against the original goal, and demo
scenarios need a pass/fail result that does not depend on the model's own judgement.

## Decisions

### 1. A `GoalCheck` is a list of literal facts, written before the run

Criteria: a regex searched in the final URL, texts the final page must show, texts the answer
must mention, and exact values in `finish.data`. Text matching ignores case and collapses
whitespace; data matching is strict JSON equality (`True` is not `1`, list order counts, numbers
compare by value). At least one criterion is required and the regex must compile.

Literal checks were chosen over an LLM judge because they are deterministic, need no provider,
and make the demo scenarios reproducible. An LLM judge for open-ended goals can be added later
as another verifier; it would not replace these checks for the scenarios.

### 2. Three verdicts, failure first

`not_met` if any criterion failed; otherwise `unverifiable` if any could not be checked (no final
observation, or expected text missing from a page text that was truncated at the observation
limit); otherwise `met`. Every criterion is reported with its status and a detail, so a verdict
says what was wrong, not only that something was.

### 3. Verification runs on the page the model finished on

The loop already holds the observation the model saw when it chose `finish`; that page is
verified. No extra observation is taken, so the verdict refers to exactly what the model saw.

### 4. The verdict does not change the run status

`status` keeps recording how the run ended (`finished` = the model claimed success);
`verdict` and `goal_met` record whether the claim holds. A run that ends without a claim
(`needs_human`, `model_error`, budget or failure limits) gets a `not_met` verdict when a check was
given. Keeping the two apart lets a trace show a model that claimed success wrongly.

### 5. Scenarios live in the package with scripted solutions

`browser_agent.scenarios` holds each scenario's goal, start page, check, and a scripted solution
(`ScriptedDecisionModel` steps that find elements by name and read the answer from the observed
page). Tests and a future demo entry point share them; the same checks will grade a real model.

## Consequences

- Substring checks can match more than intended (`"1 result"` is inside `"11 results"`);
  scenario authors must pick texts that are unambiguous for the demo site.
- A `not_met` verdict ends the run; feeding it back to the model so it can continue is a
  recovery strategy for later.
