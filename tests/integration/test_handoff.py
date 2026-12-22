"""Hand-offs to a person: real headless Chromium, the demo site, a scripted model.

The "person" is a test double that does what a person would do in the window (it navigates away
from the sign-in, as a site does after a successful sign-in) and then answers. The agent never
types into the sign-in or touches the CAPTCHA.
"""

import asyncio
from pathlib import Path

import pytest

from browser_agent.actions import ClickAction
from browser_agent.agent import MAX_HANDOFFS, AgentRun, BrowserAgent
from browser_agent.browser import BrowserSession
from browser_agent.config import BrowserSettings
from browser_agent.decision import (
    ActDecision,
    DecisionContext,
    FinishDecision,
    ScriptedDecisionModel,
    ScriptedStep,
    element_id,
    render_context,
)
from browser_agent.demo_server import DemoServer
from browser_agent.tracing import RUN_FILE, RunTrace

pytestmark = pytest.mark.browser

GOAL = "Open the store after signing in and say what its home page offers"


class Person:
    """Answers each hand-off in turn; ``fixes`` says whether it first leaves the blocked page."""

    def __init__(
        self, session: BrowserSession, demo_server: DemoServer, *answers: tuple[bool, bool]
    ) -> None:
        self.session = session
        self.landing = demo_server.url("index.html")
        self.answers = list(answers)
        self.asked: list[tuple[str, str]] = []

    async def __call__(self, reason: str, url: str) -> bool:
        self.asked.append((reason, url))
        fixes, done = self.answers.pop(0)
        if fixes:
            await self.session.page.goto(self.landing)
        return done


def finish_on_landing(ctx: DecisionContext) -> FinishDecision:
    assert not ctx.observation.signals.likely_login_wall
    assert not ctx.observation.signals.likely_captcha
    return FinishDecision(answer=f"signed in, on {ctx.observation.url}")


async def run_with(
    settings: BrowserSettings,
    demo_server: DemoServer,
    steps: list[ScriptedStep],
    *answers: tuple[bool, bool],
    page: str,
    trace_dir: Path | None = None,
) -> tuple[AgentRun, ScriptedDecisionModel, Person]:
    model = ScriptedDecisionModel(steps)
    async with BrowserSession(settings) as session:
        person = Person(session, demo_server, *answers)
        agent = BrowserAgent(session, model, trace_dir=trace_dir, human=person)
        run = await agent.run(GOAL, start_url=demo_server.url(page))
    return run, model, person


async def test_a_sign_in_on_the_start_page_is_handed_over_and_the_run_goes_on(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run, model, person = await run_with(
        settings, demo_server, [finish_on_landing], (True, True), page="account.html"
    )

    assert run.status == "finished"
    assert run.answer == f"signed in, on {demo_server.url('index.html')}"
    assert len(model.calls) == 1, "the model is asked only after the person is done"
    assert person.asked == [
        (
            f"a login form (visible password field) is shown on {demo_server.url('account.html')}; "
            "a human must sign in",
            demo_server.url("account.html"),
        )
    ]
    (handoff,) = run.handoffs
    assert (handoff.after_step, handoff.outcome) == (0, "resumed")
    assert handoff.url == demo_server.url("account.html")
    assert handoff.resumed_url == demo_server.url("index.html")
    assert handoff.waited_ms >= 0


async def test_a_sign_in_reached_by_an_action_is_handed_over_after_that_step(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    def open_account(ctx: DecisionContext) -> ActDecision:
        return ActDecision(
            action=ClickAction(agent_id=element_id(ctx, name="Account")), reason="sign in"
        )

    run, model, _ = await run_with(
        settings, demo_server, [open_account, finish_on_landing], (True, True), page="index.html"
    )

    assert run.status == "finished"
    assert len(run.steps) == 2
    assert [(h.after_step, h.outcome) for h in run.handoffs] == [(1, "resumed")]
    assert model.calls[1].observation.url == demo_server.url("index.html")
    before, after = (render_context(call) for call in model.calls)
    assert "A person took over" not in before
    assert after.index('"kind": "click"') < after.index("A person took over here: a login form")


async def test_a_captcha_is_handed_over_like_a_sign_in(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run, _, person = await run_with(
        settings, demo_server, [finish_on_landing], (True, True), page="verify.html"
    )

    assert run.status == "finished"
    assert "CAPTCHA" in person.asked[0][0]
    assert [h.outcome for h in run.handoffs] == ["resumed"]


async def test_a_page_still_blocked_is_handed_over_again(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run, model, person = await run_with(
        settings,
        demo_server,
        [finish_on_landing],
        (False, True),
        (True, True),
        page="account.html",
    )

    assert run.status == "finished"
    assert len(person.asked) == 2
    assert [h.outcome for h in run.handoffs] == ["still_blocked", "resumed"]
    assert run.handoffs[0].resumed_url == demo_server.url("account.html")
    assert len(model.calls) == 1


async def test_hand_offs_are_bounded_per_run(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    answers = [(False, True)] * (MAX_HANDOFFS + 1)
    run, model, person = await run_with(settings, demo_server, [], *answers, page="account.html")

    assert run.status == "needs_human"
    assert run.reason.endswith(f"(still blocked after {MAX_HANDOFFS} hand-offs to a person)")
    assert len(person.asked) == MAX_HANDOFFS
    assert [h.outcome for h in run.handoffs] == ["still_blocked"] * MAX_HANDOFFS
    assert model.calls == []


async def test_the_person_can_end_the_run(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run, model, _ = await run_with(settings, demo_server, [], (False, False), page="account.html")

    assert run.status == "needs_human"
    assert run.reason.endswith("; the person ended the run")
    assert [(h.outcome, h.resumed_url) for h in run.handoffs] == [("stopped", None)]
    assert model.calls == []


async def test_hand_offs_are_in_run_json(
    settings: BrowserSettings, demo_server: DemoServer, tmp_path: Path
) -> None:
    run, _, _ = await run_with(
        settings,
        demo_server,
        [finish_on_landing],
        (False, True),
        (True, True),
        page="account.html",
        trace_dir=tmp_path,
    )

    assert run.trace_dir is not None
    trace = RunTrace.model_validate_json((run.trace_dir / RUN_FILE).read_text(encoding="utf-8"))
    assert trace.status == "finished"
    assert trace.handoffs == run.handoffs
    assert [h.outcome for h in trace.handoffs] == ["still_blocked", "resumed"]


async def test_a_run_interrupted_while_waiting_keeps_its_hand_offs_in_run_json(
    settings: BrowserSettings, demo_server: DemoServer, tmp_path: Path
) -> None:
    class Interrupting(Person):
        async def __call__(self, reason: str, url: str) -> bool:
            if self.asked:
                raise asyncio.CancelledError  # Ctrl+C while the person is asked again
            return await super().__call__(reason, url)

    model = ScriptedDecisionModel([])
    async with BrowserSession(settings) as session:
        person = Interrupting(session, demo_server, (False, True))
        agent = BrowserAgent(session, model, trace_dir=tmp_path, human=person)
        with pytest.raises(asyncio.CancelledError):
            await agent.run(GOAL, start_url=demo_server.url("account.html"))

    (folder,) = await asyncio.to_thread(lambda: list(tmp_path.iterdir()))
    trace = RunTrace.model_validate_json((folder / RUN_FILE).read_text(encoding="utf-8"))
    assert trace.status == "interrupted"
    assert trace.reason == "interrupted while waiting for a person: CancelledError"
    assert [h.outcome for h in trace.handoffs] == ["still_blocked"]
