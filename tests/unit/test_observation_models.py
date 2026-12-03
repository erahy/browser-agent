from browser_agent.observation import AGENT_ID_ATTRIBUTE, agent_selector


def test_agent_selector_targets_stamped_attribute() -> None:
    assert AGENT_ID_ATTRIBUTE == "data-agent-id"
    assert agent_selector("e12") == '[data-agent-id="e12"]'


def test_agent_selector_escapes_quotes() -> None:
    assert agent_selector('a"b') == '[data-agent-id="a\\"b"]'
