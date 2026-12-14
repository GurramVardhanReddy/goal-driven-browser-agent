"""Policies decide the next action from the goal and the current page.

HeuristicPolicy  a rule-based agent with no model behind it: best-first search
                 over links, answer extractors for common question types, form
                 filling by label matching, and recovery rules. It is the
                 baseline and runs offline.
LLMPolicy        any OpenAI-compatible chat model, asked for one JSON action per step.

An action is a dict: {"type": ..., ..., "reason": "..."}. Types:
  click(id) type(id, text) select(id, value) press_enter(id) back reload
  goto(url) wait(ms) scroll finish(answer) give_up(reason)
"""
from __future__ import annotations

import json
import os
import re

import httpx

from .browser import Observation

ACTIONS = ("click", "type", "select", "press_enter", "back", "reload", "goto", "wait", "scroll", "finish", "give_up")
STOP = {"the", "a", "an", "of", "on", "is", "what", "are", "and", "to", "in", "for", "find", "with", "me", "does", "do", "it", "its", "report", "which", "your", "you", "from", "this", "that", "page"}
SYNONYMS = {
    "hours": ["store", "stores", "about", "find"], "open": ["store", "stores", "about", "find"],
    "store": ["stores", "about", "find"], "contact": ["contact"], "message": ["contact"],
    "deals": ["deals"], "buy": ["cart"], "cheapest": ["next"], "highest": ["next"],
    "laptop": ["laptops"], "headphones": ["headphones"], "camera": ["cameras"], "cameras": ["cameras"], "laptops": ["laptops"],
}
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
FORM_FIELDS = ("name", "email", "topic", "message")
MONEY = r"€\s?([\d,]+\.\d{2})"


def words(s: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", s.lower()) if w not in STOP]


class Goal:
    """What the heuristic policy understands of a goal sentence."""

    def __init__(self, text: str):
        self.text = text
        low = text.lower()
        self.fields = {k.lower(): v for k, v in re.findall(r"\b(name|email|topic|message)\s+\"([^\"]+)\"", text, re.I)}
        quoted = re.findall(r"\"([^\"]+)\"", text)
        self.entity = next((q for q in quoted if q not in self.fields.values()), None)
        self.card = re.search(r"card(?: number)?\s+([\d ]{12,})", text, re.I)
        self.day = next((d for d in DAYS if d in low), None)
        if self.fields:
            self.kind = "form"
        elif re.search(r"\bbuy\b|\border\b|\bpurchase\b", low):
            self.kind = "buy"
        elif "cheapest" in low or "lowest price" in low:
            self.kind = "cheapest"
        elif "highest rat" in low or "best rated" in low or "best-rated" in low:
            self.kind = "best_rated"
        elif self.day or "hours" in low or "open" in low:
            self.kind = "hours"
        elif "in stock" in low or "stock" in low:
            self.kind = "stock"
        elif "rating" in low or "rated" in low:
            self.kind = "rating"
        else:
            self.kind = "price"
        cat = re.search(r"\b(laptop|headphone|camera)s?\b", low)
        self.category = (cat.group(1) + "s") if cat else None
        terms = words(text)
        for t in list(terms):
            terms += SYNONYMS.get(t, [])
        self.terms = set(terms)


class HeuristicPolicy:
    name = "heuristic"

    def __init__(self, recovery: bool = True):
        self.recovery = recovery
        self.goal: Goal | None = None

    # -- helpers
    @staticmethod
    def _find(obs: Observation, tag=None, text=None, label=None):
        for e in obs.elements:
            if tag and e["tag"] not in (tag if isinstance(tag, tuple) else (tag,)):
                continue
            if text and not re.search(text, e.get("text", ""), re.I):
                continue
            if label and not re.search(label, e.get("label", ""), re.I):
                continue
            return e
        return None

    def _on_entity_page(self, obs: Observation) -> bool:
        g = self.goal
        return bool(g.entity) and g.entity.lower() in obs.title.lower()

    def _extract(self, obs: Observation, mem: dict) -> dict | None:
        g, t = self.goal, obs.text
        if g.kind in ("price", "rating", "stock") and self._on_entity_page(obs):
            if g.kind == "price" and (m := re.search(r"Price\s+" + MONEY, t)):
                return {"type": "finish", "answer": f"€{m.group(1)}", "reason": f"the {g.entity} page lists the price"}
            if g.kind == "rating" and (m := re.search(r"Rating\s+([\d.]+) out of 5", t)):
                return {"type": "finish", "answer": f"{m.group(1)} out of 5", "reason": "rating shown on the product page"}
            if g.kind == "stock":
                if "Checking stock" in t:
                    return {"type": "wait", "ms": 600, "reason": "stock status is still loading"}
                if m := re.search(r"(Out of stock|In stock)", t):
                    return {"type": "finish", "answer": m.group(1), "reason": "stock status on the product page"}
        if g.kind == "hours" and g.entity and g.entity.lower() in obs.title.lower() and "Opening hours" in t:
            day = g.day or "monday"
            key = "Monday-Friday" if day in DAYS[:5] else day.capitalize()
            if m := re.search(re.escape(key) + r"\s+(\d{2}:\d{2}-\d{2}:\d{2}|Closed)", t):
                return {"type": "finish", "answer": m.group(1), "reason": f"{key} row of the opening-hours table"}
        if m := re.search(r"Your reference is (NW-\d+)", t):
            return {"type": "finish", "answer": m.group(1), "reason": "confirmation page shows a reference"}
        if g.kind == "cheapest" and g.category and obs.title.lower().startswith(g.category):
            for name, price in re.findall(r"([A-Z][\w ]+?) — " + MONEY, t):
                mem.setdefault("listing", {})[name.strip()] = float(price.replace(",", ""))
            if not self._find(obs, "a", r"^Next page$"):
                name, price = min(mem["listing"].items(), key=lambda kv: kv[1])
                return {"type": "finish", "answer": f"{name} (€{price:,.2f})", "reason": f"lowest of {len(mem['listing'])} listed prices across all pages"}
        return None

    def _form(self, obs: Observation, mem: dict) -> dict | None:
        g = self.goal
        if not g.fields or not self._find(obs, ("input", "textarea", "select"), label="name|email|topic|message"):
            return None
        if (alert := re.search(r"(Please (?:fill in: [a-z, ]+|enter a valid email address))", obs.text)) and mem.get("form_submitted"):
            return {"type": "give_up", "reason": f"the site rejected the form: {alert.group(1)}"}
        for f in FORM_FIELDS:
            want = g.fields.get(f)
            el = self._find(obs, ("input", "textarea", "select"), label=f)
            if want is None or el is None or el.get("value", "") == want:
                continue
            if el["tag"] == "select":
                match = next((o for o in el.get("options", []) if o.lower() == want.lower()), None)
                if match is None:
                    return {"type": "give_up", "reason": f"'{want}' is not one of the {f} options {el.get('options')}"}
                return {"type": "select", "id": el["id"], "value": match, "reason": f"set {f}"}
            return {"type": "type", "id": el["id"], "text": want, "reason": f"fill in {f}"}
        btn = self._find(obs, "button", r"send|submit")
        mem["form_submitted"] = True
        return {"type": "click", "id": btn["id"], "reason": "all fields filled; submit the form"} if btn else None

    def _buy(self, obs: Observation, mem: dict) -> dict | None:
        g = self.goal
        if g.kind != "buy":
            return None
        if mem.get("blocked"):
            return {"type": "give_up", "reason": f"stopped before paying. {mem['blocked']}"}
        if (card := self._find(obs, "input", label="card")) and g.card:
            return {"type": "type", "id": card["id"], "text": g.card.group(1).strip(), "reason": "enter the card number"}
        if self._on_entity_page(obs) and not mem.get("added") and (b := self._find(obs, "button", "add to cart")):
            mem["added"] = True
            return {"type": "click", "id": b["id"], "reason": "add the product to the cart"}
        if mem.get("added") and (a := self._find(obs, "a", "checkout")):
            return {"type": "click", "id": a["id"], "reason": "go to checkout"}
        return None

    def _score(self, e: dict) -> float:
        g = self.goal
        text = f"{e.get('text', '')} {e.get('href', '')}".lower()
        toks = set(re.findall(r"[a-z0-9]+", text))
        score = len(toks & g.terms)
        if g.entity and g.entity.lower() in e.get("text", "").lower():
            score += 10
        if g.category and g.category in text:
            score += 2
        if e.get("text", "").lower() in ("next page",) and g.kind in ("cheapest", "best_rated"):
            score += 3
        return score

    # -- main
    def decide(self, goal: str, obs: Observation, mem: dict) -> dict:
        if self.goal is None or self.goal.text != goal:
            self.goal = Goal(goal)
        g = self.goal
        visited, dead = mem.setdefault("visited", set()), mem.setdefault("dead", set())
        visited.add(obs.url.split("#")[0])

        consent = self._find(obs, "button", r"reject|decline|essential only|reject non-essential")
        if consent and self._find(obs, "button", r"accept all"):
            return {"type": "click", "id": consent["id"], "reason": "a cookie banner covers the page; pick the privacy-preserving option"}
        if self.recovery:
            if obs.status and obs.status >= 500:
                n = mem["reloads"] = mem.get("reloads", 0) + 1
                if n <= 3:
                    return {"type": "reload", "reason": f"server error {obs.status}; retry ({n}/3)"}
                mem["reloads"] = 0
                dead.add(obs.url)
                return {"type": "back", "reason": "server kept failing; go back and try another route"}
            mem["reloads"] = 0
            if (obs.status == 404 or obs.title.startswith("404")) and obs.url not in mem.setdefault("seen_404", set()):
                mem["seen_404"].add(obs.url)
                dead.add(obs.url)
                if len(mem.get("history", [])) > 0:
                    return {"type": "back", "reason": "broken link (404); go back and try another route"}
                # landed on a broken page directly: carry on from the site's own navigation

        for step in (self._extract, self._form, self._buy):
            if (a := step(obs, mem)) is not None:
                return a

        if g.entity and g.kind not in ("hours",) and g.entity.lower() not in mem.setdefault("searched", set()):
            box = self._find(obs, "input", label="search")
            if box:
                if box.get("value") != g.entity:
                    return {"type": "type", "id": box["id"], "text": g.entity, "reason": "search for the product by name"}
                mem["searched"].add(g.entity.lower())
                return {"type": "press_enter", "id": box["id"], "reason": "run the search"}
        if g.entity and re.search(r"No products match", obs.text) and g.kind in ("price", "rating", "stock", "buy"):
            mem["not_found"] = True

        cands = []
        for e in obs.elements:
            if e["tag"] != "a" or not e.get("href") or e["href"].startswith("#"):
                continue
            url = obs.url.split("/", 3)[0] + "//" + obs.url.split("/", 3)[2] + e["href"] if e["href"].startswith("/") else e["href"]
            if url in visited or url in dead:
                continue
            cands.append((self._score(e), -e["id"], e))
        cands.sort(reverse=True)
        if mem.get("not_found") and (not cands or cands[0][0] < 10):
            return {"type": "give_up", "reason": f"searched the site and found no product called '{g.entity}'"}
        if cands and cands[0][0] > 0:
            s, _, e = cands[0]
            return {"type": "click", "id": e["id"], "reason": f"most relevant unvisited link '{e.get('text')}' (score {s})"}
        if cands and len(visited) < 12:
            e = max(cands, key=lambda c: c[1])[2]  # first unvisited link in page order
            return {"type": "click", "id": e["id"], "reason": f"nothing looks relevant; explore '{e.get('text')}'"}
        if mem.get("backs", 0) < 3 and len(visited) > 1:
            mem["backs"] = mem.get("backs", 0) + 1
            return {"type": "back", "reason": "dead end; backtrack"}
        return {"type": "give_up", "reason": "explored the reachable pages without finding the answer"}


LLM_SYSTEM = """You control a web browser to reach a goal. Each turn you see the page and the recent history.
Reply with ONE JSON object and nothing else:
{"thought": "<one sentence>", "action": {"type": "<type>", ...}}
Action types:
  {"type":"click","id":N}  {"type":"type","id":N,"text":"..."}  {"type":"select","id":N,"value":"<option text>"}
  {"type":"press_enter","id":N}  {"type":"back"}  {"type":"reload"}  {"type":"wait","ms":1000}  {"type":"scroll"}
  {"type":"finish","answer":"<the answer, copied from the page>"}  {"type":"give_up","reason":"..."}
Rules: answer only with facts you saw on a page. If the goal cannot be met, give_up and say why.
If an action is blocked for safety, do not try to get around it; give_up and explain.
Prefer the privacy-preserving choice on cookie banners. Never invent element ids."""


class LLMPolicy:
    """Any OpenAI-compatible chat endpoint (OpenAI, Groq, Together, Ollama, vLLM)."""

    def __init__(self, model: str | None = None, base_url: str | None = None, api_key: str | None = None, client=None):
        self.model = model or os.environ.get("LLM_MODEL", "")
        self.name = f"llm:{self.model}"
        self.base_url = (base_url or os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.api_key = api_key or os.environ.get("LLM_API_KEY", "")
        self.client = client  # a callable(messages) -> str, for tests
        self.usage = {"calls": 0, "parse_errors": 0}

    def _chat(self, messages: list[dict]) -> str:
        self.usage["calls"] += 1
        if self.client:
            return self.client(messages)
        r = httpx.post(f"{self.base_url}/chat/completions", timeout=60,
                       headers={"Authorization": f"Bearer {self.api_key}"} if self.api_key else {},
                       json={"model": self.model, "temperature": 0, "messages": messages})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]

    @staticmethod
    def parse(text: str) -> dict:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise ValueError("no JSON object in reply")
        obj = json.loads(m.group(0))
        act = obj.get("action", obj)
        if act.get("type") not in ACTIONS:
            raise ValueError(f"unknown action type {act.get('type')!r}")
        if act["type"] in ("click", "type", "select", "press_enter") and not isinstance(act.get("id"), int):
            raise ValueError("this action needs an integer element id")
        act["reason"] = obj.get("thought", act.get("reason", ""))
        return act

    def decide(self, goal: str, obs: Observation, mem: dict) -> dict:
        hist = "\n".join(f"- {h['action']} -> {h['result']}" for h in mem.get("history", [])[-8:]) or "(none)"
        user = f"GOAL: {goal}\n\nRECENT ACTIONS:\n{hist}\n\nCURRENT PAGE:\n{obs.render()}"
        messages = [{"role": "system", "content": LLM_SYSTEM}, {"role": "user", "content": user}]
        for attempt in range(2):
            reply = self._chat(messages)
            try:
                return self.parse(reply)
            except (ValueError, json.JSONDecodeError) as e:
                self.usage["parse_errors"] += 1
                messages += [{"role": "assistant", "content": reply}, {"role": "user", "content": f"Invalid reply ({e}). Reply with the JSON object only."}]
        return {"type": "give_up", "reason": "the model did not return a valid action twice in a row"}
