from typing import Any

import pytest
from pydantic import JsonValue, ValidationError

from browser_agent.evaluation import GoalCheck, GoalVerdict, verify_goal
from browser_agent.evaluation.goal import start_page_warning
from browser_agent.observation.models import PageObservation, PageSignals
from browser_agent.scenarios import SCENARIOS, scenario

URL = "http://127.0.0.1:8000/search.html?q=Ryzen&brand="


def observation(**overrides: Any) -> PageObservation:
    fields: dict[str, Any] = {
        "document_id": "doc-1",
        "url": URL,
        "title": "Search - Laptop Shop (demo)",
        "text": "Search laptops 2 results Lumen 13 - Brightline  Lumen 15   Studio - Brightline",
        "text_truncated": False,
        "elements": (),
        "interactive_total": 0,
        "interactive_visible": 0,
        "elements_truncated": False,
        "signals": PageSignals(has_password_field=False, likely_captcha=False, captcha_markers=()),
    }
    fields.update(overrides)
    return PageObservation.model_validate(fields)


def verify(
    check: GoalCheck,
    *,
    answer: str = "2 laptops: Lumen 13, Lumen 15 Studio",
    data: dict[str, JsonValue] | None = None,
    page: PageObservation | None = None,
    no_page: bool = False,
) -> GoalVerdict:
    return verify_goal(
        check,
        answer=answer,
        data={"count": 2} if data is None else data,
        observation=None if no_page else (page or observation()),
    )


class TestGoalCheck:
    def test_needs_at_least_one_criterion(self) -> None:
        with pytest.raises(ValidationError, match="at least one criterion"):
            GoalCheck()

    def test_rejects_invalid_url_pattern(self) -> None:
        with pytest.raises(ValidationError, match="not a valid regular expression"):
            GoalCheck(url_pattern="search(")

    def test_rejects_blank_expected_text(self) -> None:
        with pytest.raises(ValidationError, match="must not be empty"):
            GoalCheck(page_text=("  ",))

    def test_rejects_unknown_fields(self) -> None:
        with pytest.raises(ValidationError):
            GoalCheck.model_validate({"page_text": ["x"], "answer_regex": "y"})


class TestVerifyGoal:
    def test_all_criteria_pass(self) -> None:
        check = GoalCheck(
            url_pattern=r"q=Ryzen",
            page_text=("2 RESULTS", "lumen 15 studio"),
            answer_text=("Lumen 13",),
            data={"count": 2},
        )
        verdict = verify(check)
        assert verdict.status == "met"
        assert verdict.met
        assert verdict.reason == "all 5 criteria passed"
        assert [c.status for c in verdict.criteria] == ["passed"] * 5

    def test_page_text_match_ignores_case_and_whitespace(self) -> None:
        verdict = verify(GoalCheck(page_text=("Lumen 15 Studio",)))
        assert verdict.met, "the page text has 'Lumen 15   Studio' with extra spaces"

    def test_a_failed_criterion_means_not_met(self) -> None:
        check = GoalCheck(url_pattern=r"q=Intel", data={"count": 2})
        verdict = verify(check)
        assert verdict.status == "not_met"
        assert verdict.reason == "1 of 2 criteria failed: url matches /q=Intel/"
        url, data = verdict.criteria
        assert (url.status, url.detail) == ("failed", f"final url is {URL}")
        assert data.status == "passed"

    def test_wrong_and_missing_data(self) -> None:
        check = GoalCheck(data={"count": 2, "models": ["Lumen 13"]})
        verdict = verify(check, data={"count": 3})
        assert verdict.status == "not_met"
        count, models = verdict.criteria
        assert (count.status, count.detail) == ("failed", "got 3")
        assert (models.status, models.detail) == ("failed", "key missing from the finish data")

    @pytest.mark.parametrize(
        ("actual", "expected", "equal"),
        [
            (2, 2.0, True),
            (True, 1, False),
            (1, True, False),
            (["a", "b"], ["b", "a"], False),
            ({"x": [1, {"y": False}]}, {"x": [1, {"y": False}]}, True),
            ({"x": 1, "extra": 2}, {"x": 1}, False),
            ("2", 2, False),
        ],
    )
    def test_data_equality_is_strict_json_equality(
        self, actual: JsonValue, expected: JsonValue, equal: bool
    ) -> None:
        verdict = verify(GoalCheck(data={"k": expected}), data={"k": actual})
        assert verdict.met is equal

    def test_missing_answer_text_fails(self) -> None:
        verdict = verify(GoalCheck(answer_text=("Aero 14",)))
        assert verdict.status == "not_met"
        assert verdict.criteria[0].detail == "not found in the answer"

    def test_text_missing_from_a_truncated_page_is_unverifiable(self) -> None:
        page = observation(text="Search laptops 2 res", text_truncated=True)
        verdict = verify(GoalCheck(page_text=("Lumen 13",)), page=page)
        assert verdict.status == "unverifiable"
        assert verdict.criteria[0].detail == "not in the observed text, which was truncated"

    def test_text_found_on_a_truncated_page_still_passes(self) -> None:
        page = observation(text_truncated=True)
        assert verify(GoalCheck(page_text=("Lumen 13",)), page=page).met

    def test_page_criteria_without_an_observation_are_unverifiable(self) -> None:
        check = GoalCheck(url_pattern="search", page_text=("x",), data={"count": 2})
        verdict = verify(check, no_page=True)
        assert verdict.status == "unverifiable"
        assert [c.status for c in verdict.criteria] == ["unverifiable", "unverifiable", "passed"]

    def test_a_failure_outranks_unverifiable(self) -> None:
        check = GoalCheck(page_text=("x",), data={"count": 5})
        assert verify(check, no_page=True).status == "not_met"

    def test_feedback_says_what_failed_without_the_expected_value(self) -> None:
        check = GoalCheck(
            url_pattern=r"q=Intel",
            page_text=("Aero 14", "Pico 12"),
            answer_text=("Aero 14",),
            data={"count": 1, "models": ["Aero 14"]},
        )
        verdict = verify(check, data={"count": 2})
        assert verdict.status == "not_met"
        assert [c.feedback for c in verdict.criteria] == [
            f"the final page ({URL}) is not the page the goal needs",
            "the final page does not show a text the goal needs",
            "the final page does not show a text the goal needs",
            "the answer does not mention a fact the goal needs",
            "data['count'] has a wrong value: got 2",
            "data has no 'models' value",
        ]
        for criterion in verdict.criteria:
            assert "Intel" not in criterion.feedback
            assert "Aero 14" not in criterion.feedback
            assert "Pico 12" not in criterion.feedback

    def test_passed_criteria_have_no_feedback(self) -> None:
        verdict = verify(GoalCheck(data={"count": 2}))
        assert verdict.met
        assert verdict.criteria[0].feedback == ""

    def test_unverifiable_criteria_explain_what_could_not_be_checked(self) -> None:
        page = observation(text="Search laptops 2 res", text_truncated=True)
        verdict = verify(GoalCheck(page_text=("Lumen 13",)), page=page)
        assert verdict.criteria[0].feedback == (
            "a text the goal needs is not in the observed part of the final page"
        )
        assert verify(GoalCheck(url_pattern="x"), no_page=True).criteria[0].feedback == (
            "no final page was observed"
        )

    def test_no_claim_verdict(self) -> None:
        verdict = GoalVerdict.no_claim("needs_human", "a CAPTCHA is shown")
        assert verdict.status == "not_met"
        assert verdict.reason == (
            "the run ended as needs_human without a finish claim: a CAPTCHA is shown"
        )
        assert verdict.criteria == ()


class TestScenarios:
    def test_names_are_unique_and_looked_up(self) -> None:
        names = [s.name for s in SCENARIOS]
        assert len(names) == len(set(names)) == 10
        assert scenario("extract-detail-specs").start_path == "index.html"

    def test_unknown_name_lists_the_known_ones(self) -> None:
        with pytest.raises(KeyError, match="search-by-processor"):
            scenario("nope")

    def test_scripted_solutions_are_fresh_lists(self) -> None:
        first = SCENARIOS[0].scripted_solution()
        assert first is not SCENARIOS[0].scripted_solution()


class TestStartPageWarning:
    def test_page_criteria_that_already_hold_are_named(self) -> None:
        check = GoalCheck(url_pattern=r"q=Ryzen", page_text=("2 RESULTS",), data={"count": 2})
        assert start_page_warning(check, observation()) == (
            "the start page already meets every page criterion of the goal check "
            "(url matches /q=Ryzen/; page shows '2 RESULTS'), so they cannot show that the run "
            "reached its goal"
        )

    @pytest.mark.parametrize(
        "check",
        [
            GoalCheck(url_pattern=r"detail\.html", page_text=("2 results",)),
            GoalCheck(url_pattern=r"q=Ryzen", page_text=("Pico 12",)),
            GoalCheck(answer_text=("Lumen 13",), data={"count": 2}),
        ],
        ids=["url-not-yet", "text-not-yet", "no-page-criteria"],
    )
    def test_no_warning_unless_every_page_criterion_holds(self, check: GoalCheck) -> None:
        assert start_page_warning(check, observation()) is None

    def test_text_missing_from_a_truncated_page_does_not_count_as_holding(self) -> None:
        page = observation(text="Search laptops", text_truncated=True)
        assert start_page_warning(GoalCheck(page_text=("2 results",)), page) is None
