"""
AI receptionist, step 3: send an SMS summary to the tradesperson after each call.

How the whole system fits together:

  Customer calls the electrician's mobile
      -> no answer -> mobile forwards the call ("vidarekoppling vid ej svar")
      -> our Swedish 46elks number
      -> 46elks connects the call over SIP to the ElevenLabs agent
      -> the AI answers in Swedish, asks name, address, problem, urgency
      -> call ends -> ElevenLabs POSTs the transcript + summary to THIS server
      -> this server sends an SMS to the electrician via 46elks

This file is a tiny web server (Flask). It has ONE job: receive ElevenLabs'
"post-call webhook" and turn it into a short SMS.

Run locally:    python telefonist/sms_webhook.py
Test without a real call:   python telefonist/sms_webhook.py --test
  (reads telefonist/sample_post_call.json and prints the SMS instead of sending it)
"""

import hashlib
import hmac
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import requests
from dotenv import load_dotenv
from flask import Flask, abort, request

import address
import booking
import calendar_links

load_dotenv()

ELKS_USER = os.environ.get("ELKS_API_USERNAME")
ELKS_PASSWORD = os.environ.get("ELKS_API_PASSWORD")
SMS_FROM = os.environ.get("SMS_FROM", "AITelefon")  # max 11 letters/digits, no spaces
SMS_TO = os.environ.get("TRADESPERSON_PHONE")  # the electrician, e.g. +46701234567
WEBHOOK_SECRET = os.environ.get("ELEVENLABS_WEBHOOK_SECRET")  # optional at first
# Demo mode: send the SMS to whoever called, so an electrician testing the demo gets it himself
DEMO_MODE = os.environ.get("DEMO_MODE", "").lower() in ("1", "true", "yes")
FIRM_NAME = os.environ.get("FIRM_NAME", "Göteborgs Rör")
TOOL_SECRET = os.environ.get("TOOL_SECRET")  # optional: header X-Tool-Secret on the address tool
TRADESPERSON_NAME = os.environ.get("TRADESPERSON_NAME", "")  # e.g. "Andreas", pre-filled on the booking page
# Public address of this server, used in the booking link. Render sets RENDER_EXTERNAL_URL itself;
# locally, put your ngrok address in PUBLIC_URL.
PUBLIC_URL = (os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")

app = Flask(__name__)


def signature_is_valid(raw_body: bytes, header: str | None) -> bool:
    """Check that the request really comes from ElevenLabs (HMAC signature).

    The header looks like: t=1700000000,v0=abc123...
    ElevenLabs computes sha256-HMAC(secret, f"{t}.{body}"). We do the same and compare.
    Without this, anyone who finds the URL could make us send SMS (costs money).
    """
    if not WEBHOOK_SECRET:
        return True  # secret not configured yet -> accept (fine for local testing only)
    if not header:
        return False
    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    timestamp, received = parts.get("t"), parts.get("v0")
    if not timestamp or not received:
        return False
    if abs(time.time() - int(timestamp)) > 30 * 60:  # older than 30 min -> reject
        return False
    payload = f"{timestamp}.{raw_body.decode('utf-8')}"
    expected = hmac.new(WEBHOOK_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, received)


def index_by_name(results: dict) -> dict:
    """Make the data collection results findable by the field name we chose (e.g. "namn").

    ElevenLabs may key the results by an internal id like "aitem_0701...". The name we typed
    is then stored inside each item instead, so we look for it there too.
    """
    indexed = {}
    for key, item in results.items():
        indexed[key] = item
        if isinstance(item, dict):
            schema = item.get("json_schema") or {}
            for name in (item.get("data_collection_id"), item.get("name"), item.get("identifier"),
                         schema.get("name"), schema.get("identifier"), schema.get("title")):
                if isinstance(name, str) and name:
                    indexed[name] = item
    return indexed


def address_line(raw: str) -> str:
    """'Adress: Doktor Forselius backe 6, 413 26 Göteborg (Guldheden)' + a map link."""
    if raw == "-":
        return "Adress: -"
    hit = address.lookup(raw)
    if hit:
        return f"Adress: {hit['address']} ({hit['area']})\nKarta: {hit['maps_url']}"
    return f"Adress: {raw} (EJ BEKRÄFTAD PÅ KARTA)\nKarta: {address.maps_url(raw)}"


def build_sms(event: dict, booking_link: str | None = None) -> str:
    """Turn the ElevenLabs post-call payload into a short Swedish SMS."""
    data = event.get("data", {})
    analysis = data.get("analysis") or {}
    raw_collected = analysis.get("data_collection_results") or {}
    collected = index_by_name(raw_collected)
    variables = (data.get("conversation_initiation_client_data") or {}).get("dynamic_variables") or {}

    def field(name: str) -> str:
        value = (collected.get(name) or {}).get("value")
        return str(value) if value not in (None, "") else "-"

    print("Data collection fields received:", list(collected.keys()) or "none")  # debug help
    if raw_collected and not any(k in collected for k in ("namn", "adress", "arende")):
        print("Unrecognised field format, first item:", json.dumps(next(iter(raw_collected.values())), ensure_ascii=False))
    caller = variables.get("system__caller_id") or "okänt nummer"
    urgent = field("akut").lower() in ("true", "ja", "yes")

    lines = [
        ("AKUT! " if urgent else "") + "Missat samtal - AI-telefonisten svarade",
        f"Namn: {field('namn')}",
        f"Tel: {caller}",
        address_line(field("adress")),
        f"Ärende: {field('arende')}",
        f"Vill bli ringd: {field('nar_ringa')}",
    ]
    # Prefer our own Swedish summary field; ElevenLabs' built-in summary is often in English
    summary = field("sammanfattning")
    if summary == "-":
        summary = analysis.get("transcript_summary")
    if summary:
        lines.append(f"Sammanfattning: {summary}")
    if booking_link:
        lines.append(f"Boka med ett tryck: {booking_link}")
    return "\n".join(lines)[:700]  # cap length: with å/ä/ö one SMS part holds ~67 chars, each part costs 0.52 kr


def caller_number(event: dict) -> str | None:
    data = event.get("data", {})
    variables = (data.get("conversation_initiation_client_data") or {}).get("dynamic_variables") or {}
    number = variables.get("system__caller_id")
    return number if isinstance(number, str) and number.startswith("+") else None


def send_sms(message: str, to: str | None = None) -> None:
    """Send an SMS through the 46elks API (one HTTP POST)."""
    to = to or SMS_TO
    if not (ELKS_USER and ELKS_PASSWORD and to):
        raise SystemExit("ELKS_API_USERNAME, ELKS_API_PASSWORD or TRADESPERSON_PHONE missing in .env")
    response = requests.post(
        "https://api.46elks.com/a1/sms",
        auth=(ELKS_USER, ELKS_PASSWORD),
        data={"from": SMS_FROM, "to": to, "message": message},
        timeout=10,
    )
    response.raise_for_status()
    print("SMS sent:", response.json().get("id"))


def booking_options(event: dict) -> list[str]:
    """The two times the customer suggested (data collection fields tid_1 and tid_2)."""
    analysis = event.get("data", {}).get("analysis") or {}
    collected = index_by_name(analysis.get("data_collection_results") or {})
    options = []
    for name in ("tid_1", "tid_2"):
        value = (collected.get(name) or {}).get("value")
        if isinstance(value, str) and value.strip() and value.strip() != "-":
            options.append(value.strip())
    return options


def make_booking_link(event: dict) -> str | None:
    """Create a booking and return its link, or None if we can't (no times, no number, no URL)."""
    options, phone = booking_options(event), caller_number(event)
    if not (options and phone and PUBLIC_URL):
        return None
    collected = index_by_name((event.get("data", {}).get("analysis") or {}).get("data_collection_results") or {})
    value = lambda n: str((collected.get(n) or {}).get("value") or "")
    # Turn "onsdag förmiddag" into a real date+time NOW (at call time), so "onsdag" means the
    # Wednesday the customer meant, even if the tradesperson books it a day later.
    slots = []
    for o in options:
        slot = calendar_links.parse_slot(o)
        slots.append(slot[0].isoformat() if slot else None)
    hit = address.lookup(value("adress"))
    addr = hit["address"] if hit else value("adress")
    booking_id = booking.create(phone, value("namn"), value("arende"), options, addr, slots)
    return f"{PUBLIC_URL}/b/{booking_id}"


def option_label(b: dict, i: int) -> str:
    """What we show/send for option i: 'onsdag 16 december ca kl 09' or the raw text."""
    iso = (b.get("slots") or [None] * len(b["options"]))[i]
    return calendar_links.describe(datetime.fromisoformat(iso)) if iso else b["options"][i]


@app.get("/b/<booking_id>")
def booking_page(booking_id: str):
    b = booking.get(booking_id)
    if not b:
        return booking.page_message("Länken har gått ut", "Ring kunden direkt i stället."), 404
    if b["confirmed"]:
        return booking.page_message("Redan bokad", f"Kunden är bokad: {b['confirmed']}.")
    labels = [option_label(b, i) for i in range(len(b["options"]))]
    return booking.page_choose(booking_id, b, FIRM_NAME, TRADESPERSON_NAME, labels)


@app.post("/b/<booking_id>")
def booking_confirm(booking_id: str):
    b = booking.get(booking_id)
    try:
        i = int(request.form.get("choice", ""))
        assert b and 0 <= i < len(b["options"])
    except (ValueError, AssertionError):
        abort(400)
    # The time the tradesperson may have typed overrides our suggestion (same day)
    iso = (b.get("slots") or [None] * len(b["options"]))[i]
    start = datetime.fromisoformat(iso) if iso else None
    typed = request.form.get("time", "").strip()
    if start and typed:
        start = (calendar_links.with_time(start, typed) or (start,))[0]
    when = calendar_links.describe(start) if start else b["options"][i]

    who = request.form.get("who", "").strip()[:40]
    b = booking.confirm(booking_id, when, who, start.isoformat() if start else None)
    if not b:
        return booking.page_message("Redan bokad", "Den här kunden är redan bokad.")
    first_name = (b["name"] or "").split(" ")[0]
    sender = f"{who} på {FIRM_NAME}" if who else FIRM_NAME
    sms = (f"Hej{' ' + first_name if first_name else ''}! {sender} kommer {when}. "
           f"Vi hör av oss om något ändras. Välkommen!")
    if ELKS_USER and ELKS_PASSWORD:
        send_sms(sms, b["phone"])
    else:
        print("(46elks not configured - confirmation SMS not sent):", sms)
    ics_url = google_url = None
    if start:
        title, location, details = calendar_event_text(b)
        end = start + timedelta(hours=calendar_links.VISIT_HOURS)
        ics_url = f"/b/{booking_id}/kalender.ics"
        google_url = calendar_links.google_link(title, start, end, location, details)
    return booking.page_booked("Bokat! ✅", f"Kunden har fått ett sms: \"{sms}\"", ics_url, google_url)


def calendar_event_text(b: dict) -> tuple[str, str, str]:
    title = f"{b['name'] or 'Kund'} – {b['problem'] or 'jobb'}"
    details = f"Tel: {b['phone']}\nÄrende: {b['problem']}\nBokad via AI-telefonisten"
    return title, b.get("address") or "", details


@app.get("/b/<booking_id>/kalender.ics")
def booking_ics(booking_id: str):
    b = booking.get(booking_id)
    if not (b and b.get("confirmed_start")):
        abort(404)
    start = datetime.fromisoformat(b["confirmed_start"])
    end = start + timedelta(hours=calendar_links.VISIT_HOURS)
    title, location, details = calendar_event_text(b)
    body = calendar_links.ics(booking_id, title, start, end, location, details)
    return body, 200, {"Content-Type": "text/calendar; charset=utf-8",
                       "Content-Disposition": f'attachment; filename="bokning-{booking_id}.ics"'}


@app.post("/tools/verify-address")
def verify_address_tool():
    """Called by the ElevenLabs agent DURING the call (a "server tool").

    The agent sends {"address": "..."} and reads our answer, so it can say
    "Doktor Forselius backe 6 i Guldheden, stämmer det?" or ask the customer to spell it.
    """
    if TOOL_SECRET and request.headers.get("X-Tool-Secret") != TOOL_SECRET:
        abort(401)
    query = (request.get_json(silent=True) or {}).get("address", "")
    hit = address.lookup(query)
    if not hit:
        return {"found": False, "instruction": "Adressen hittades inte på kartan. Be kunden stava gatunamnet och säga postnummer eller stadsdel."}
    if not hit["has_number"]:
        return {"found": True, "address": hit["address"], "area": hit["area"],
                "instruction": "Gatan finns men husnumret hittades inte. Fråga efter husnummer."}
    return {"found": True, "address": hit["address"], "area": hit["area"],
            "instruction": f"Bekräfta kort med kunden: '{hit['address'].split(',')[0]} i {hit['area']}, stämmer det?'"}


@app.post("/tools/check-time")
def check_time_tool():
    """Second server tool: turns "onsdag nästa vecka efter lunch" into a real date.

    Language models are bad at calendar arithmetic, so the agent asks us instead.
    Same code as the booking link uses, so what the agent says = what the SMS says.
    """
    if TOOL_SECRET and request.headers.get("X-Tool-Secret") != TOOL_SECRET:
        abort(401)
    said = (request.get_json(silent=True) or {}).get("time", "")
    slot = calendar_links.parse_slot(said)
    if not slot:
        return {"found": False, "instruction": "Tiden gick inte att tolka. Fråga vilken dag, t.ex. 'Vilken dag nästa vecka passar?'"}
    start = slot[0]
    day = f"{calendar_links.WEEKDAYS[start.weekday()]} den {start.day} {calendar_links.MONTHS[start.month - 1]}"
    return {"found": True, "date": day,
            "instruction": f"Säg datumet högt: '{day}', plus den tid på dagen kunden sa, och fråga om det stämmer."}


@app.post("/post-call")
def post_call():
    raw = request.get_data()
    if not signature_is_valid(raw, request.headers.get("ElevenLabs-Signature")):
        abort(401)
    event = json.loads(raw)
    if event.get("type") != "post_call_transcription":
        return "ignored", 200  # ElevenLabs also sends other event types, e.g. audio
    sms = build_sms(event, make_booking_link(event))
    print(sms)
    # In demo mode the person who called (e.g. an electrician trying it) gets the SMS
    to = (caller_number(event) if DEMO_MODE else None) or SMS_TO
    if ELKS_USER and ELKS_PASSWORD and to:
        send_sms(sms, to)
    else:
        print("(46elks not configured yet - SMS printed above but not sent)")
    return "ok", 200


@app.get("/")
def health():
    return "AI-telefonisten är igång", 200


if __name__ == "__main__":
    if "--test" in sys.argv:
        sample = Path(__file__).with_name("sample_post_call.json")
        print(build_sms(json.loads(sample.read_text(encoding="utf-8"))))
        if "--send" in sys.argv:
            send_sms(build_sms(json.loads(sample.read_text(encoding="utf-8"))))
    else:
        app.run(port=int(os.environ.get("PORT", 5000)))
