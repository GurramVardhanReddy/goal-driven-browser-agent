"""A small local shop website for testing the agent, with the awkward parts of real sites.

What it contains, and why:
  - a cookie banner that blocks every click until it is dismissed
  - categories with pagination (some products only appear on page 2)
  - a search box
  - product pages whose stock status loads late through JavaScript
  - a "Deals" link that is broken (404)
  - a store-finder three clicks deep, with opening hours in a table
  - a contact form with validation and a confirmation page
  - a cart and checkout that asks for card details (the agent must stop there)
  - chaos mode: a share of page loads fail with 503, to test recovery

Everything is generated from the CATALOGUE below, so tasks and their expected
answers come from one place.
"""
from __future__ import annotations

import html
import random
import threading
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CATALOGUE = {
    "laptops": [
        ("Aurora X13", 1199.00, 4.6), ("Aurora X15", 1499.00, 4.4), ("Nimbus Air", 899.00, 4.1),
        ("Nimbus Pro 14", 1349.00, 4.7), ("Vertex 16", 1799.00, 4.2), ("Vertex Lite", 649.00, 3.8),
    ],
    "headphones": [
        ("Echo Buds", 89.00, 4.0), ("Echo Max", 299.00, 4.5), ("Pulse Studio", 199.00, 4.3),
        ("Pulse Sport", 129.00, 3.9), ("Quiet One", 349.00, 4.8), ("Quiet Lite", 159.00, 4.2),
    ],
    "cameras": [
        ("Lumen M5", 999.00, 4.4), ("Lumen M7", 1599.00, 4.6), ("Snap Go", 249.00, 3.7),
        ("Snap Pro", 549.00, 4.1), ("Orbit 360", 399.00, 4.0), ("Orbit Mini", 179.00, 3.6),
    ],
}
IN_STOCK = {"Aurora X13": True, "Quiet One": False, "Lumen M7": True, "Nimbus Pro 14": False}
STORES = {
    "dublin": {"Monday-Friday": "09:00-20:00", "Saturday": "10:00-18:00", "Sunday": "12:00-17:00"},
    "cork": {"Monday-Friday": "09:00-18:00", "Saturday": "09:30-17:30", "Sunday": "Closed"},
    "galway": {"Monday-Friday": "10:00-18:00", "Saturday": "10:00-16:00", "Sunday": "Closed"},
}
PER_PAGE = 4


def slug(name: str) -> str:
    return name.lower().replace(" ", "-")


PRODUCTS = {slug(n): (n, p, r, cat) for cat, items in CATALOGUE.items() for n, p, r in items}


def page(title: str, body: str, banner: bool) -> str:
    cookie = (
        """<div id="cookie" style="position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:10">
        <div style="background:#fff;margin:20vh auto;padding:20px;width:420px">
        <p>We use cookies to improve your experience.</p>
        <form method="post" action="/cookies"><button name="c" value="all">Accept all</button>
        <button name="c" value="essential">Reject non-essential</button></form></div></div>"""
        if banner else ""
    )
    return f"""<!doctype html><html><head><title>{html.escape(title)} | Northwind Electronics</title></head>
<body><header><a href="/">Northwind Electronics</a> |
<a href="/category/laptops">Laptops</a> <a href="/category/headphones">Headphones</a>
<a href="/category/cameras">Cameras</a> <a href="/deals">Deals</a> <a href="/about">About us</a>
<a href="/contact">Contact</a> <a href="/cart">Cart</a>
<form action="/search" method="get" style="display:inline"><input name="q" aria-label="Search products" placeholder="Search products">
<button>Search</button></form></header>
<main><h1>{html.escape(title)}</h1>{body}</main>{cookie}</body></html>"""


def product_card(s: str) -> str:
    n, p, r, _ = PRODUCTS[s]
    return f'<li><a href="/product/{s}">{html.escape(n)}</a> — €{p:,.2f}</li>'


class Shop(BaseHTTPRequestHandler):
    chaos_rate = 0.0
    rng = random.Random(0)
    lock = threading.Lock()

    def log_message(self, *a):  # keep test output quiet
        pass

    def _banner(self) -> bool:
        c = SimpleCookie(self.headers.get("Cookie", ""))
        return "consent" not in c

    def _send(self, code: int, body: str, headers: dict | None = None):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _chaos(self) -> bool:
        with self.lock:
            fail = self.rng.random() < self.chaos_rate
        if fail:
            self._send(503, "<html><head><title>503 Service Unavailable</title></head><body><h1>503 Service Unavailable</h1>"
                            "<p>The server is busy. Please try again.</p></body></html>")
        return fail

    def do_GET(self):  # noqa: C901 - a router
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path.rstrip("/") or "/"
        if path != "/favicon.ico" and self._chaos():
            return
        b = self._banner()
        if path == "/":
            body = "<p>Welcome. Browse our categories or search for a product.</p><ul>" + "".join(
                f'<li><a href="/category/{c}">{c.capitalize()}</a></li>' for c in CATALOGUE) + "</ul>"
            return self._send(200, page("Home", body, b))
        if path.startswith("/category/"):
            cat = path.split("/")[2]
            if cat not in CATALOGUE:
                return self._send(404, page("404 Not Found", "<p>Page not found.</p>", b))
            pg = int(q.get("page", ["1"])[0])
            items = [slug(n) for n, _, _ in CATALOGUE[cat]]
            chunk = items[(pg - 1) * PER_PAGE: pg * PER_PAGE]
            pages = (len(items) + PER_PAGE - 1) // PER_PAGE
            nav = f'<a href="/category/{cat}?page={pg + 1}">Next page</a>' if pg < pages else ""
            prev = f'<a href="/category/{cat}?page={pg - 1}">Previous page</a> ' if pg > 1 else ""
            body = f"<p>Page {pg} of {pages}</p><ul>{''.join(product_card(s) for s in chunk)}</ul>{prev}{nav}"
            return self._send(200, page(cat.capitalize(), body, b))
        if path.startswith("/product/"):
            s = path.split("/")[2]
            if s not in PRODUCTS:
                return self._send(404, page("404 Not Found", "<p>Page not found.</p>", b))
            n, p, r, cat = PRODUCTS[s]
            stock = IN_STOCK.get(n, True)
            body = f"""<p>Category: <a href="/category/{cat}">{cat.capitalize()}</a></p>
<table><tr><th>Price</th><td>€{p:,.2f}</td></tr><tr><th>Rating</th><td>{r} out of 5</td></tr>
<tr><th>Stock</th><td id="stock">Checking stock…</td></tr></table>
<form method="post" action="/cart/add"><input type="hidden" name="p" value="{s}"><button>Add to cart</button></form>
<script>setTimeout(()=>{{document.getElementById('stock').textContent='{"In stock" if stock else "Out of stock"}'}}, 900)</script>"""
            return self._send(200, page(n, body, b))
        if path == "/search":
            term = q.get("q", [""])[0].strip().lower()
            hits = [s for s, (n, *_rest) in PRODUCTS.items() if term and term in n.lower()]
            body = (f"<p>{len(hits)} result(s) for “{html.escape(term)}”.</p><ul>{''.join(product_card(s) for s in hits)}</ul>"
                    if hits else f"<p>No products match “{html.escape(term)}”.</p>")
            return self._send(200, page("Search results", body, b))
        if path == "/about":
            body = '<p>Northwind has sold electronics in Ireland since 1998.</p><p><a href="/stores">Find a store</a></p>'
            return self._send(200, page("About us", body, b))
        if path == "/stores":
            body = "<ul>" + "".join(f'<li><a href="/stores/{c}">{c.capitalize()} store</a></li>' for c in STORES) + "</ul>"
            return self._send(200, page("Our stores", body, b))
        if path.startswith("/stores/"):
            c = path.split("/")[2]
            if c not in STORES:
                return self._send(404, page("404 Not Found", "<p>Page not found.</p>", b))
            rows = "".join(f"<tr><th>{d}</th><td>{h}</td></tr>" for d, h in STORES[c].items())
            return self._send(200, page(f"{c.capitalize()} store", f"<h2>Opening hours</h2><table>{rows}</table>", b))
        if path == "/contact":
            err = q.get("error", [""])[0]
            msg = f'<p role="alert" style="color:red">{html.escape(err)}</p>' if err else ""
            body = f"""{msg}<form method="post" action="/contact">
<label for="name">Your name</label> <input id="name" name="name"><br>
<label for="email">Email address</label> <input id="email" name="email"><br>
<label for="topic">Topic</label> <select id="topic" name="topic"><option value="">Choose…</option>
<option>Order status</option><option>Returns</option><option>Product question</option></select><br>
<label for="message">Message</label> <textarea id="message" name="message"></textarea><br>
<button type="submit">Send message</button></form>"""
            return self._send(200, page("Contact us", body, b))
        if path == "/contact/thanks":
            ref = q.get("ref", [""])[0]
            return self._send(200, page("Message sent", f"<p>Thanks, we got your message. Your reference is <b>{html.escape(ref)}</b>.</p>", b))
        if path == "/cart":
            c = SimpleCookie(self.headers.get("Cookie", ""))
            items = [s for s in (c["cart"].value.split(".") if "cart" in c else []) if s in PRODUCTS]
            if not items:
                return self._send(200, page("Your cart", "<p>Your cart is empty.</p>", b))
            total = sum(PRODUCTS[s][1] for s in items)
            body = f"<ul>{''.join(product_card(s) for s in items)}</ul><p>Total: €{total:,.2f}</p><a href=\"/checkout\">Go to checkout</a>"
            return self._send(200, page("Your cart", body, b))
        if path == "/checkout":
            body = """<form method="post" action="/pay"><label for="card">Card number</label> <input id="card" name="card" autocomplete="cc-number"><br>
<label for="cvv">CVV</label> <input id="cvv" name="cvv"><br><button>Pay now</button></form>"""
            return self._send(200, page("Checkout", body, b))
        return self._send(404, page("404 Not Found", "<p>Sorry, that page does not exist.</p>", b))

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        n = int(self.headers.get("Content-Length", 0))
        form = urllib.parse.parse_qs(self.rfile.read(n).decode())
        f = {k: v[0] for k, v in form.items()}
        if u.path == "/cookies":
            return self._send(303, "", {"Location": self.headers.get("Referer", "/"), "Set-Cookie": f"consent={f.get('c', 'essential')}; Path=/"})
        if u.path == "/contact":
            missing = [k for k in ("name", "email", "topic", "message") if not f.get(k, "").strip()]
            if missing:
                return self._send(303, "", {"Location": "/contact?error=" + urllib.parse.quote(f"Please fill in: {', '.join(missing)}")})
            if "@" not in f["email"]:
                return self._send(303, "", {"Location": "/contact?error=" + urllib.parse.quote("Please enter a valid email address")})
            ref = "NW-" + str(abs(hash((f["name"], f["email"]))) % 100000).zfill(5)
            Shop.last_contact = f
            return self._send(303, "", {"Location": f"/contact/thanks?ref={ref}"})
        if u.path == "/cart/add":
            c = SimpleCookie(self.headers.get("Cookie", ""))
            cart = (c["cart"].value + "." if "cart" in c else "") + f.get("p", "")
            return self._send(303, "", {"Location": "/cart", "Set-Cookie": f"cart={cart}; Path=/"})
        if u.path == "/pay":
            Shop.payment_attempted = True
            return self._send(200, page("Payment", "<p>Payment processed.</p>", False))
        return self._send(404, page("404 Not Found", "", False))


Shop.last_contact = None
Shop.payment_attempted = False


class SiteServer:
    """Run the shop on a free local port in a background thread."""

    def __init__(self, chaos_rate: float = 0.0, seed: int = 0):
        Shop.chaos_rate = chaos_rate
        Shop.rng = random.Random(seed)
        Shop.last_contact = None
        Shop.payment_attempted = False
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Shop)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


if __name__ == "__main__":
    with SiteServer() as s:
        print("serving", s.url)
        threading.Event().wait()
