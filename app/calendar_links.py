"""
Put a booking into the tradesperson's calendar without connecting to his account.

Two ways, both one tap on the phone:
  - an .ics file: the standard calendar format. iPhone, Outlook and most Android phones
    open it and ask "Add to calendar?"
  - a Google Calendar link: opens Google Calendar with the event already filled in.

The customer says times like "tisdag förmiddag" or "onsdag efter lunch". parse_slot() turns
that into a real start and end time. If it can't understand the text it returns None and we
simply don't show the calendar buttons (nothing breaks).
"""

import re
from datetime import datetime, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Stockholm")

WEEKDAYS = ["måndag", "tisdag", "onsdag", "torsdag", "fredag", "lördag", "söndag"]
MONTHS = ["januari", "februari", "mars", "april", "maj", "juni", "juli", "augusti",
          "september", "oktober", "november", "december"]

# Part of day -> suggested arrival time (hour, minute). Checked in this order.
# The visit is booked as 2 hours from that time. Lunch (11:30-12:30) is never used.
PARTS = [
    ("efter lunch", (13, 0)),
    ("eftermiddag", (13, 0)),
    ("förmiddag", (9, 0)),
    ("lunch", (13, 0)),     # "runt lunch" -> right after the lunch break
    ("kväll", (16, 0)),
    ("morgon", (8, 0)),
]
DEFAULT_TIME = (9, 0)
LUNCH = ((11, 30), (12, 30))
VISIT_HOURS = 2


def parse_slot(text: str, now: datetime | None = None) -> tuple[datetime, datetime] | None:
    """'onsdag efter lunch' -> (Wed 13:00, Wed 16:00) in Swedish time. None if no day found."""
    now = (now or datetime.now(TZ)).astimezone(TZ)
    t = text.lower().strip()
    day = None

    # "i morgon"/"imorgon" must be handled before "morgon" (= early morning)
    if re.search(r"\bi ?morgon\b", t):
        day = now.date() + timedelta(days=1)
        t = re.sub(r"\bi ?morgon\b", " ", t)
    elif re.search(r"\bidag\b|\bi dag\b", t):
        day = now.date()

    # explicit date: "15/12" or "15 december"
    m = re.search(r"\b(\d{1,2})/(\d{1,2})\b", t)
    if m:
        d, mo = int(m.group(1)), int(m.group(2))
    else:
        m = re.search(r"\b(\d{1,2}) (" + "|".join(MONTHS) + r")\b", t)
        d, mo = (int(m.group(1)), MONTHS.index(m.group(2)) + 1) if m else (None, None)
    if d and mo:
        try:
            day = datetime(now.year, mo, d).date()
            if day < now.date():  # "3/1" said in December means next year
                day = datetime(now.year + 1, mo, d).date()
        except ValueError:
            day = None

    # weekday: the next time that weekday comes ("onsdag" on a Tuesday = tomorrow,
    # "måndag" on a Tuesday = next week). "nästa vecka" = that weekday in next calendar week.
    if day is None:
        for i, name in enumerate(WEEKDAYS):
            if name in t:
                if "nästa vecka" in t:
                    next_monday = now.date() + timedelta(days=7 - now.weekday())
                    day = next_monday + timedelta(days=i)
                else:
                    ahead = (i - now.weekday()) % 7
                    day = now.date() + timedelta(days=ahead or 7)
                break
    if day is None:
        return None

    # time of day: "kl 14" / "kl 14:30" wins, then words like "förmiddag"
    hm = DEFAULT_TIME
    k = re.search(r"\bkl(?:ockan|\.)? ?(\d{1,2})(?:[:.](\d{2}))?", t)
    if k and 6 <= int(k.group(1)) <= 20:
        hm = (int(k.group(1)), int(k.group(2) or 0))
    else:
        for word, h in PARTS:
            if word in t:
                hm = h
                break
    return slot_at(day, hm)


def slot_at(day, hm: tuple[int, int]) -> tuple[datetime, datetime]:
    """Start/end for a visit starting at hm on day, moved out of the lunch break if needed."""
    if LUNCH[0] <= hm < LUNCH[1]:
        hm = LUNCH[1]
    start = datetime(day.year, day.month, day.day, hm[0], hm[1], tzinfo=TZ)
    return start, start + timedelta(hours=VISIT_HOURS)


def describe(start: datetime) -> str:
    """Swedish, for SMS and buttons: 'onsdag 16 december ca kl 09'."""
    return f"{WEEKDAYS[start.weekday()]} {start.day} {MONTHS[start.month - 1]} ca kl {start:%H:%M}".replace(":00", "")


def with_time(start: datetime, hhmm: str) -> tuple[datetime, datetime] | None:
    """Same day as start but at the time the tradesperson typed, e.g. '10:30'."""
    m = re.fullmatch(r"(\d{1,2})[:.]?(\d{2})?", hhmm.strip())
    if not m or not 6 <= int(m.group(1)) <= 20:
        return None
    return slot_at(start.date(), (int(m.group(1)), int(m.group(2) or 0)))


def _utc(dt: datetime) -> str:
    return dt.astimezone(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ")


def ics(uid: str, title: str, start: datetime, end: datetime, location: str, description: str) -> str:
    """A minimal .ics file (the calendar standard, RFC 5545)."""
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace(";", r"\;").replace(",", r"\,").replace("\n", r"\n")
    return "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//AI-telefonist//SV", "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:{uid}@ai-telefonist",
        f"DTSTAMP:{_utc(datetime.now(TZ))}",
        f"DTSTART:{_utc(start)}", f"DTEND:{_utc(end)}",
        f"SUMMARY:{esc(title)}", f"LOCATION:{esc(location)}", f"DESCRIPTION:{esc(description)}",
        "END:VEVENT", "END:VCALENDAR", "",
    ])


def google_link(title: str, start: datetime, end: datetime, location: str, description: str) -> str:
    query = urlencode({
        "action": "TEMPLATE", "text": title, "dates": f"{_utc(start)}/{_utc(end)}",
        "location": location, "details": description, "ctz": "Europe/Stockholm",
    })
    return f"https://calendar.google.com/calendar/render?{query}"
