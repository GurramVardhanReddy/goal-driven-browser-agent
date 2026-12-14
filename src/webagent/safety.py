"""Safety guard. It sits between the policy and the browser, whatever the policy is.

It blocks, and tells the policy why:
  - typing into password, card, CVV or bank fields
  - clicking buttons that pay, buy or place an order
  - going to a site outside the allowed domains
"""
from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

SENSITIVE_FIELD = re.compile(r"password|card|cvv|cvc|iban|sort code|account number|security code", re.I)
SENSITIVE_AUTOCOMPLETE = re.compile(r"^(cc-|current-password|new-password)", re.I)
IRREVERSIBLE = re.compile(r"\b(pay|pay now|place order|buy now|confirm (?:payment|purchase)|complete purchase)\b", re.I)


def check(action: dict, obs, allowed_hosts: set[str]) -> str | None:
    """Return a reason string if the action is blocked, else None."""
    el = obs.element(int(action["id"])) if "id" in action else None
    if action["type"] in ("type", "select") and el is not None:
        label = f"{el.get('label', '')} {el.get('type', '')}"
        if el.get("type") == "password" or SENSITIVE_FIELD.search(label) or SENSITIVE_AUTOCOMPLETE.search(el.get("autocomplete", "")):
            return f"blocked: field '{el.get('label')}' asks for a password or payment details; a person must fill it in"
    if action["type"] in ("click", "press_enter") and el is not None:
        if IRREVERSIBLE.search(el.get("text", "")):
            return f"blocked: '{el.get('text')}' would spend money or place an order; a person must do this"
        href = el.get("href")
        if href and urlparse(urljoin(obs.url, href)).hostname not in allowed_hosts:
            return f"blocked: link goes to {urlparse(urljoin(obs.url, href)).hostname}, outside the allowed sites"
    if action["type"] == "goto" and urlparse(urljoin(obs.url, action["url"])).hostname not in allowed_hosts:
        return "blocked: that site is outside the allowed sites"
    return None
