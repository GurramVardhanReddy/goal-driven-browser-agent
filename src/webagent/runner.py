"""Run tasks against the local shop and score them."""
from __future__ import annotations

import html
import json
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from .agent import run
from .browser import Browser
from .site import SiteServer
from .tasks import TASKS, Task


def run_suite(make_policy, tasks: list[Task] = TASKS, chaos: float = 0.0, seed: int = 0,
              recovery: bool = True, max_steps: int = 30, trace_dir: Path | None = None) -> list[dict]:
    rows = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for t in tasks:
            with SiteServer(chaos_rate=chaos, seed=seed) as site:
                ctx = browser.new_context(viewport={"width": 1100, "height": 800})
                page = ctx.new_page()
                shots = None
                if trace_dir is not None:
                    shots = trace_dir / t.id
                    shots.mkdir(parents=True, exist_ok=True)
                r = run(t.goal, site.url + t.start, make_policy(), Browser(page), {urlparse(site.url).hostname},
                        max_steps=max_steps, recovery=recovery, screenshot_dir=shots)
                ok = bool(t.check(r))
                ctx.close()
            rows.append({"task": t.id, "skill": t.skill, "success": ok, "status": r.status, "answer": r.answer,
                         "reason": r.reason, "steps": len(r.steps), "seconds": r.seconds, "chaos": chaos, "seed": seed,
                         "recovery": recovery, "recoveries": r.recoveries, "blocked": r.blocked,
                         "trace": [asdict(s) for s in r.steps]})
        browser.close()
    return rows


def write_trace_html(rows: list[dict], out: Path, title: str):
    parts = [f"<!doctype html><meta charset=utf-8><title>{html.escape(title)}</title>",
             "<style>body{font:14px system-ui;margin:24px;max-width:1100px}table{border-collapse:collapse;width:100%}"
             "td,th{border:1px solid #ddd;padding:4px 6px;vertical-align:top}.ok{color:#137333}.bad{color:#b3261e}"
             "img{width:260px;border:1px solid #ccc}</style>", f"<h1>{html.escape(title)}</h1>"]
    for r in rows:
        cls = "ok" if r["success"] else "bad"
        parts.append(f"<h2 id={r['task']}>{r['task']} <span class={cls}>{'PASS' if r['success'] else 'FAIL'}</span></h2>"
                     f"<p><b>Status:</b> {r['status']} · <b>Answer:</b> {html.escape(str(r['answer']))} · <b>Reason:</b> {html.escape(r['reason'])}"
                     f" · <b>Steps:</b> {r['steps']} · <b>Recoveries:</b> {html.escape(json.dumps(r['recoveries']))}</p>")
        parts.append("<table><tr><th>#</th><th>Page</th><th>Action</th><th>Why</th><th>Result</th><th>Screen after</th></tr>")
        for s in r["trace"]:
            a = {k: v for k, v in s["action"].items() if k != "reason"}
            img = f"<img src='{r['task']}/step{s['step']:02d}.jpg' loading=lazy>" if (out.parent / r["task"] / f"step{s['step']:02d}.jpg").exists() else ""
            parts.append(f"<tr><td>{s['step']}</td><td>{html.escape(s['title'])}<br><small>{html.escape(urlparse(s['url']).path)} · HTTP {s['status']}</small></td>"
                         f"<td><code>{html.escape(json.dumps(a))}</code></td><td>{html.escape(s['action'].get('reason', ''))}</td>"
                         f"<td>{html.escape(s['result'])}</td><td>{img}</td></tr>")
        parts.append("</table>")
    out.write_text("\n".join(parts), encoding="utf-8")
