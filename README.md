# AI Receptionist for Tradespeople

A Swedish-speaking AI phone receptionist for plumbers and electricians who can't answer while they're on a job.

**Without the receptionist:** a customer calls, nobody answers, and they call the next company.
**With it:** the AI answers, takes down the job and sends the tradesperson a ready-to-book SMS. The tradesperson books it with one tap and the customer gets a confirmation.

## How it works

```
Customer calls the tradesperson's mobile
   │  (not answered → forwarded)
   ▼
Swedish number (46elks) ──SIP──► Voice agent (ElevenLabs)
                                   │  during the call it uses tools on our server:
                                   │   • verify_address → checks the address on a map (OpenStreetMap)
                                   │   • check_time     → turns "next Wednesday after lunch" into a real date
                                   ▼
                        post-call webhook (HMAC-signed)
                                   ▼
                 Flask server (this repo, runs on Render)
                                   │
        ┌──────────────────────────┴───────────────────────────┐
        ▼                                                       ▼
SMS to tradesperson: name, verified address               Booking page (mobile):
+ map link, problem, urgency, two time options      ──►    tap a time → customer gets a
+ one-tap booking link                                     confirmation SMS, and the tradesperson
                                                           gets an .ics / Google Calendar link
```

## Features
- Natural Swedish conversation. It switches to English if the caller speaks English, and the SMS stays in Swedish.
- Collects only the essentials (problem, name, address, urgency, preferred times) and never gives DIY advice.
- **Address check during the call:** "Doktor Forselius backe 6 in Guldheden, is that right?" It handles typos and missing house numbers.
- **Date logic done in code, not by the LLM:** "Wednesday next week" → 23 Dec, with the lunch break skipped.
- Booking with one tap, a confirmation SMS to the customer, and calendar export (.ics and a Google Calendar link). No app and no login.
- Webhook signature verification (HMAC-SHA256) and secrets kept in environment variables.
- Demo mode: the SMS goes to whoever calls, so a prospect can try it on their own phone.
- Discloses that it is a digital receptionist in the greeting (EU AI Act, Art. 50).

## Stack
Python · Flask · gunicorn · ElevenLabs Agents (voice + LLM) · 46elks (Swedish number, SIP, SMS) · OpenStreetMap (Nominatim/Photon) · Render

## Files
| File | What it does |
|---|---|
| `app/sms_webhook.py` | Flask app: post-call webhook, tool endpoints, booking pages, SMS |
| `app/booking.py` | Booking storage and mobile booking pages |
| `app/calendar_links.py` | Swedish time phrases → real dates; .ics and Google Calendar links |
| `app/address.py` | Address lookup with typo-tolerant fallback |
| `app/agent_prompt.md` | System prompt, data fields and tool setup for the voice agent |

## Run locally
```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # fill in your own keys
python app/sms_webhook.py --test   # prints the SMS for a sample call
```

## Cost per call (approx.)
About 4.50 SEK for a 2-minute call, covering voice minutes, the SIP leg and the SMS. Prices are from the providers' public pricing pages (Dec 2026).
