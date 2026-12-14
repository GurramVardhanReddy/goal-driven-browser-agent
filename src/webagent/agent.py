"""The agent loop: observe -> decide -> safety check -> act -> repeat, until the goal is met.

Stops when the policy finishes or gives up, or when the step budget runs out.
Handles, independently of the policy:
  - action errors (missing element, blocked click, timeout): reported back, the run continues
  - loops: the same action on the same page three times is refused and the policy is told
  - safety: password/payment fields, payment buttons and off-site links are blocked
With recovery=False the first action error ends the run (the ablation baseline).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from . import safety
from .browser import ActionError, Browser


@dataclass
class StepRecord:
    step: int
    url: str
    title: str
    status: int | None
    action: dict
    result: str
    seconds: float


@dataclass
class RunResult:
    goal: str
    status: str  # finished | gave_up | budget_exhausted | error
    answer: str | None
    reason: str
    steps: list[StepRecord] = field(default_factory=list)
    recoveries: dict = field(default_factory=dict)
    blocked: list[str] = field(default_factory=list)
    final_url: str = ""
    seconds: float = 0.0


def _key(action: dict) -> str:
    return "|".join(f"{k}={action[k]}" for k in sorted(action) if k != "reason")


def run(goal: str, start_url: str, policy, browser: Browser, allowed_hosts: set[str],
        max_steps: int = 30, recovery: bool = True, screenshot_dir=None) -> RunResult:
    t0 = time.perf_counter()
    mem: dict = {"history": []}
    rec = {"action_errors": 0, "loops_refused": 0, "reloads": 0, "backtracks": 0, "waits": 0}
    res = RunResult(goal, "budget_exhausted", None, f"no result within {max_steps} steps")
    browser.goto(start_url)
    obs = browser.observe()
    seen: dict[str, int] = {}
    for i in range(1, max_steps + 1):
        ts = time.perf_counter()
        if not recovery and obs.status and obs.status >= 400:
            res.status, res.reason = "error", f"page returned HTTP {obs.status} and recovery is off"
            break
        action = policy.decide(goal, obs, mem)
        a_type = action["type"]
        if a_type in ("finish", "give_up"):
            res.status = "finished" if a_type == "finish" else "gave_up"
            res.answer = action.get("answer")
            res.reason = action.get("reason", "")
            res.steps.append(StepRecord(i, obs.url, obs.title, obs.status, action, "stop", round(time.perf_counter() - ts, 3)))
            break
        k = f"{obs.fingerprint()}::{_key(action)}"
        seen[k] = seen.get(k, 0) + 1
        # reload, wait and back are meant to be repeated; the policy bounds them itself
        if seen[k] >= 3 and a_type not in ("reload", "wait", "back", "scroll"):
            result = "refused: you have tried this exact action on this page twice already; choose something else"
            rec["loops_refused"] += 1
            mem.setdefault("dead", set()).add(obs.element(action["id"]).get("href", "") if "id" in action and obs.element(action["id"]) else "")
        elif (why := safety.check(action, obs, allowed_hosts)) is not None:
            result = why
            res.blocked.append(why)
            mem["blocked"] = why
        else:
            try:
                result = browser.act(action, obs)
                rec["reloads"] += a_type == "reload"
                rec["backtracks"] += a_type == "back"
                rec["waits"] += a_type == "wait"
            except ActionError as e:
                result = f"error: {e}"
                rec["action_errors"] += 1
                if not recovery:
                    res.status, res.reason = "error", f"action failed and recovery is off: {e}"
                    res.steps.append(StepRecord(i, obs.url, obs.title, obs.status, action, result, round(time.perf_counter() - ts, 3)))
                    break
        mem["history"].append({"action": {k2: v for k2, v in action.items() if k2 != "reason"}, "result": result})
        res.steps.append(StepRecord(i, obs.url, obs.title, obs.status, action, result, round(time.perf_counter() - ts, 3)))
        if screenshot_dir is not None:
            browser.page.screenshot(path=str(screenshot_dir / f"step{i:02d}.jpg"), type="jpeg", quality=45)
        try:
            obs = browser.observe()
        except Exception as e:  # noqa: BLE001 - a page that cannot be read is an action error too
            res.status, res.reason = "error", f"could not read the page: {e}"
            break
    res.recoveries = rec
    res.final_url = browser.page.url
    res.seconds = round(time.perf_counter() - t0, 2)
    return res
