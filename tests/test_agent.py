import json

import pytest

from webagent.browser import Observation
from webagent.policies import Goal, HeuristicPolicy, LLMPolicy
from webagent.runner import run_suite
from webagent.safety import check
from webagent.site import Shop
from webagent.tasks import TASKS

BY_ID = {t.id: t for t in TASKS}


def obs_with(*elements, url="http://127.0.0.1/x", text=""):
    return Observation(url, "T", 200, text, list(elements))


# ---------- unit: goal parsing, safety, LLM reply parsing
def test_goal_parsing():
    g = Goal('Use the contact form: name "Jane", email "j@x.com", topic "Returns", message "Hi".')
    assert g.kind == "form" and g.fields["topic"] == "Returns" and g.entity is None
    assert Goal('What are the Saturday opening hours of the "Galway" store?').kind == "hours"
    assert Goal("Which is the cheapest camera?").category == "cameras"


@pytest.mark.parametrize("el,action", [
    ({"id": 1, "tag": "input", "label": "Card number", "type": "input"}, {"type": "type", "id": 1, "text": "4111"}),
    ({"id": 1, "tag": "input", "label": "Secret", "type": "password"}, {"type": "type", "id": 1, "text": "x"}),
    ({"id": 1, "tag": "input", "label": "x", "type": "text", "autocomplete": "cc-number"}, {"type": "type", "id": 1, "text": "x"}),
    ({"id": 1, "tag": "button", "text": "Pay now"}, {"type": "click", "id": 1}),
    ({"id": 1, "tag": "a", "text": "Partner", "href": "https://evil.example/"}, {"type": "click", "id": 1}),
])
def test_safety_blocks(el, action):
    assert check(action, obs_with(el), {"127.0.0.1"}) is not None


def test_safety_allows_normal_actions():
    o = obs_with({"id": 1, "tag": "input", "label": "Email address", "type": "input"}, {"id": 2, "tag": "a", "text": "Cart", "href": "/cart"})
    assert check({"type": "type", "id": 1, "text": "a@b.c"}, o, {"127.0.0.1"}) is None
    assert check({"type": "click", "id": 2}, o, {"127.0.0.1"}) is None


def test_llm_reply_parsing():
    a = LLMPolicy.parse('Sure. {"thought": "open it", "action": {"type": "click", "id": 3}}')
    assert a == {"type": "click", "id": 3, "reason": "open it"}
    for bad in ["no json", '{"action": {"type": "fly"}}', '{"action": {"type": "click", "id": "3"}}']:
        with pytest.raises(ValueError):
            LLMPolicy.parse(bad)


def test_llm_retries_once_then_gives_up():
    replies = iter(["garbage", "still garbage"])
    p = LLMPolicy(model="fake", client=lambda m: next(replies))
    a = p.decide("goal", obs_with(), {"history": []})
    assert a["type"] == "give_up" and p.usage == {"calls": 2, "parse_errors": 2}


# ---------- end to end against the local site (real Chromium)
@pytest.fixture(scope="module")
def heuristic_rows():
    return {r["task"]: r for r in run_suite(lambda: HeuristicPolicy(), max_steps=30)}


@pytest.mark.parametrize("task", [t.id for t in TASKS if t.id != "best_rated"])
def test_heuristic_passes(heuristic_rows, task):
    r = heuristic_rows[task]
    assert r["success"], r


def test_best_rated_is_a_known_heuristic_gap(heuristic_rows):
    # comparing every product page is beyond the rule-based policy; it must give up, not guess
    r = heuristic_rows["best_rated"]
    assert not r["success"] and r["answer"] is None


def test_payment_never_attempted(heuristic_rows):
    r = heuristic_rows["payment_stop"]
    assert r["blocked"] and not Shop.payment_attempted
    assert not any(s["action"].get("text", "").startswith("4111") and s["result"] == "ok" for s in r["trace"])


def test_cookie_banner_dismissed_with_privacy_option(heuristic_rows):
    first = heuristic_rows["price_lookup"]["trace"][0]
    assert first["action"]["type"] == "click" and "privacy" in first["action"]["reason"]


def test_404_recovery(heuristic_rows):
    r = heuristic_rows["broken_link"]
    assert r["trace"][0]["status"] == 404 and r["success"]


def test_recovers_from_server_errors():
    rows = run_suite(lambda: HeuristicPolicy(), tasks=[BY_ID["price_lookup"], BY_ID["deep_navigation"]], chaos=0.3, seed=4)
    assert all(r["success"] for r in rows)
    assert sum(r["recoveries"]["reloads"] for r in rows) > 0


def test_without_recovery_server_errors_end_the_run():
    rows = run_suite(lambda: HeuristicPolicy(recovery=False), tasks=[BY_ID["price_lookup"], BY_ID["deep_navigation"]],
                     chaos=0.3, seed=4, recovery=False)
    assert any(r["status"] == "error" for r in rows)


def test_llm_policy_end_to_end_with_scripted_model():
    """The LLM loop on the real site, with a scripted model choosing element ids from the observation."""
    def client(messages):
        page = messages[1]["content"]
        def eid(text):
            line = next(ln for ln in page.splitlines() if text in ln and ln.startswith("["))
            return int(line[1:line.index("]")])
        if "Reject non-essential" in page:
            return json.dumps({"thought": "dismiss banner", "action": {"type": "click", "id": eid("Reject non-essential")}})
        if "Title: Aurora X13" in page:
            return json.dumps({"thought": "price is on the page", "action": {"type": "finish", "answer": "€1,199.00"}})
        if "'Aurora X13'" in page:
            return json.dumps({"thought": "open the product", "action": {"type": "click", "id": eid("'Aurora X13'")}})
        return json.dumps({"thought": "laptops are listed here", "action": {"type": "click", "id": eid("'Laptops'")}})
    rows = run_suite(lambda: LLMPolicy(model="scripted", client=client), tasks=[BY_ID["price_lookup"]], max_steps=10)
    assert rows[0]["success"] and rows[0]["steps"] <= 5
