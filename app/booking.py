"""
Booking with one tap (version 1, no calendar needed).

Flow:
  1. During the call the AI asks the customer for two times that suit them.
  2. The SMS to the tradesperson gets ONE short link: https://.../b/Ab3xY9
  3. The link opens a tiny mobile page with buttons: [time 1] [time 2] [I'll call myself]
  4. One tap -> the customer gets an SMS confirming when the tradesperson is coming.

Why a short id instead of putting all data in the link?
  The SMS contains å/ä/ö, so one SMS part only fits ~67 characters and every part costs 0.52 kr.
  A short link keeps the SMS cheap and doesn't look like spam.

Storage: a small JSON file (bookings.json). Simple and good enough for a pilot.
If the server restarts and the file is gone, the page just says "ring kunden" - nothing breaks.
"""

import html
import json
import secrets
import threading
import time
from pathlib import Path

STORE = Path(__file__).with_name("bookings.json")
_lock = threading.Lock()  # two requests at once must not overwrite each other's file writes
MAX_AGE_DAYS = 14


def _load() -> dict:
    try:
        return json.loads(STORE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save(data: dict) -> None:
    STORE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def create(customer_phone: str, name: str, problem: str, options: list[str], address: str = "",
           slots: list[str | None] | None = None) -> str:
    """Save a pending booking and return its short id."""
    booking_id = secrets.token_urlsafe(5)  # 7 random characters, impossible to guess
    with _lock:
        data = _load()
        cutoff = time.time() - MAX_AGE_DAYS * 86400
        data = {k: v for k, v in data.items() if v["created"] > cutoff}  # drop old ones
        data[booking_id] = {
            "phone": customer_phone,
            "name": name,
            "problem": problem,
            "address": address,
            "slots": slots or [None] * len(options),  # ISO start times we suggest, None if unclear
            "options": options,
            "created": time.time(),
            "confirmed": None,
        }
        _save(data)
    return booking_id


def get(booking_id: str) -> dict | None:
    return _load().get(booking_id)


def confirm(booking_id: str, choice: str, who: str = "", start_iso: str | None = None) -> dict | None:
    """Mark the booking as confirmed. Returns None if already confirmed or missing."""
    with _lock:
        data = _load()
        booking = data.get(booking_id)
        if not booking or booking["confirmed"]:
            return None
        booking["confirmed"] = choice
        booking["who"] = who
        booking["confirmed_start"] = start_iso
        _save(data)
        return booking


# ---------- tiny mobile web pages (plain HTML, no framework needed) ----------

STYLE = """
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
 body{font-family:-apple-system,system-ui,sans-serif;max-width:420px;margin:0 auto;padding:24px;
      background:#f6f7f9;color:#111}
 h1{font-size:22px;margin:0 0 4px} p{color:#444;line-height:1.4}
 .card{background:#fff;border-radius:14px;padding:16px;margin:16px 0;box-shadow:0 1px 3px #0001}
 input{width:100%;box-sizing:border-box;padding:14px;font-size:17px;border:1px solid #ccd;border-radius:12px}
 label{font-weight:600;display:block;margin:16px 0 6px}
 button,.btn{display:block;width:100%;box-sizing:border-box;padding:16px;margin:10px 0;border:0;
      border-radius:12px;font-size:17px;font-weight:600;text-align:center;text-decoration:none}
 .primary{background:#1a7f4b;color:#fff} .secondary{background:#e7e9ee;color:#111}
</style>
"""


def page_choose(booking_id: str, booking: dict, firm: str, default_who: str = "",
                labels: list[str] | None = None) -> str:
    e = html.escape
    labels = labels or booking["options"]
    # One form: name + optional time + one submit button per suggested time.
    # The pressed button sends its number (0 or 1).
    buttons = "".join(
        f'<button class="primary" name="choice" value="{i}">Boka {e(label)}'
        f'<br><small style="font-weight:400">kunden sa: "{e(o)}"</small></button>'
        for i, (label, o) in enumerate(zip(labels, booking["options"]))
    )
    buttons = (f'<form method="post" action="/b/{booking_id}">'
               f'<label for="who">Vem åker?</label>'
               f'<input id="who" name="who" value="{e(default_who)}" placeholder="t.ex. Andreas">'
               f'<label for="time">Annat klockslag samma dag? (valfritt)</label>'
               f'<input id="time" name="time" inputmode="numeric" placeholder="t.ex. 10:30">'
               f'{buttons}</form>')
    return f"""<!doctype html><title>Boka kund</title>{STYLE}
<h1>Boka in {e(booking['name'] or 'kunden')}</h1>
<p>{e(firm)}</p>
<div class="card"><b>Ärende:</b> {e(booking['problem'] or '-')}<br><b>Adress:</b> {e(booking.get('address') or '-')}<br><b>Tel:</b> {e(booking['phone'])}</div>
<p>Kunden föreslog de här tiderna. Ett tryck så får kunden en bekräftelse via sms.</p>
{buttons}
<a class="btn secondary" href="tel:{e(booking['phone'])}">Jag ringer kunden själv</a>"""


def page_booked(title: str, text: str, ics_url: str | None, google_url: str | None) -> str:
    e = html.escape
    cal = ""
    if ics_url:
        cal = (f'<p>Lägg in jobbet i din kalender:</p>'
               f'<a class="btn primary" href="{e(ics_url)}">Lägg till i kalendern (iPhone/Outlook)</a>'
               f'<a class="btn secondary" href="{e(google_url)}">Lägg till i Google Kalender</a>')
    return f"""<!doctype html><title>{e(title)}</title>{STYLE}
<h1>{e(title)}</h1><p>{e(text)}</p>{cal}"""


def page_message(title: str, text: str) -> str:
    return f"""<!doctype html><title>{html.escape(title)}</title>{STYLE}
<h1>{html.escape(title)}</h1><p>{html.escape(text)}</p>"""
