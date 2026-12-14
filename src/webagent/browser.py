"""Playwright wrapper: turn a page into an observation, and run one action on it.

An observation is what the policy sees: URL, title, HTTP status, visible text,
and a numbered list of the elements it can act on. Elements are tagged in the
page with a `data-aid` attribute so an action can name one by number.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from playwright.sync_api import Error as PWError
from playwright.sync_api import Page

TAG_JS = r"""
() => {
  const vis = el => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const labelOf = el => {
    if (el.id) { const l = document.querySelector(`label[for="${el.id}"]`); if (l) return l.innerText.trim(); }
    return el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('name') || '';
  };
  const out = [];
  let i = 0;
  for (const el of document.querySelectorAll('a[href], button, input:not([type=hidden]), select, textarea, [role=button]')) {
    if (!vis(el)) continue;
    i += 1;
    el.setAttribute('data-aid', String(i));
    const tag = el.tagName.toLowerCase();
    const item = {id: i, tag, text: (el.innerText || el.value || '').trim().slice(0, 80)};
    if (tag === 'a') item.href = el.getAttribute('href');
    if (tag === 'input' || tag === 'textarea' || tag === 'select') {
      item.label = labelOf(el); item.type = el.getAttribute('type') || tag;
      item.autocomplete = el.getAttribute('autocomplete') || '';
      item.value = el.value || '';
    }
    if (tag === 'select') item.options = [...el.options].map(o => o.text);
    out.push(item);
  }
  return out;
}
"""


@dataclass
class Observation:
    url: str
    title: str
    status: int | None
    text: str
    elements: list[dict] = field(default_factory=list)

    def element(self, aid: int) -> dict | None:
        return next((e for e in self.elements if e["id"] == aid), None)

    def render(self, max_text: int = 2500) -> str:
        """Compact text form, for an LLM prompt and for traces."""
        lines = [f"URL: {self.url}", f"Title: {self.title}", f"HTTP status: {self.status}", "", "Page text:", self.text[:max_text], "", "Elements:"]
        for e in self.elements:
            desc = e.get("text") or e.get("label") or ""
            extra = f" href={e['href']}" if e.get("href") else ""
            if e["tag"] in ("input", "textarea", "select"):
                extra += f" field='{e.get('label', '')}' value='{e.get('value', '')}'"
                if e.get("options"):
                    extra += f" options={e['options']}"
            lines.append(f"[{e['id']}] {e['tag']} '{desc}'{extra}")
        return "\n".join(lines)

    def fingerprint(self) -> str:
        return f"{self.url}|{hash(self.text[:1000])}|{''.join(str(e.get('value', '')) for e in self.elements)}"


class ActionError(RuntimeError):
    pass


class Browser:
    def __init__(self, page: Page, timeout_ms: int = 3000):
        self.page = page
        self.timeout_ms = timeout_ms
        self.last_status: int | None = None
        page.on("response", self._on_response)

    def _on_response(self, resp):
        if resp.request.is_navigation_request() and resp.request.frame == self.page.main_frame:
            self.last_status = resp.status

    def goto(self, url: str):
        self.page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms * 3)

    def observe(self) -> Observation:
        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=self.timeout_ms)
        except PWError:
            pass
        elements = self.page.evaluate(TAG_JS)
        text = self.page.inner_text("body") if self.page.query_selector("body") else ""
        return Observation(self.page.url, self.page.title(), self.last_status, " ".join(text.split()), elements)

    def act(self, action: dict, obs: Observation) -> str:
        kind = action["type"]
        loc = None
        if "id" in action:
            if obs.element(int(action["id"])) is None:
                raise ActionError(f"there is no element [{action['id']}] on this page")
            loc = self.page.locator(f'[data-aid="{int(action["id"])}"]').first
        try:
            if kind == "click":
                loc.click(timeout=self.timeout_ms)
            elif kind == "type":
                loc.fill(str(action["text"]), timeout=self.timeout_ms)
            elif kind == "select":
                loc.select_option(label=str(action["value"]), timeout=self.timeout_ms)
            elif kind == "press_enter":
                loc.press("Enter", timeout=self.timeout_ms)
            elif kind == "back":
                self.page.go_back(wait_until="domcontentloaded", timeout=self.timeout_ms * 3)
            elif kind == "reload":
                self.page.reload(wait_until="domcontentloaded", timeout=self.timeout_ms * 3)
            elif kind == "goto":
                self.goto(action["url"])
            elif kind == "wait":
                self.page.wait_for_timeout(int(action.get("ms", 1000)))
            elif kind == "scroll":
                self.page.mouse.wheel(0, 800)
            else:
                raise ActionError(f"unknown action {kind!r}")
        except PWError as e:
            msg = str(e).splitlines()[0]
            if "intercepts pointer events" in str(e):
                msg = "click blocked: another element (an overlay or popup) is covering the page"
            raise ActionError(msg) from None
        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=self.timeout_ms)
        except PWError:
            pass
        return "ok"
