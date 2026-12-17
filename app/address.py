"""
Check an address against a map, so a typo like "Forzelius" doesn't send the plumber astray.

Uses Nominatim, OpenStreetMap's free address search (no API key). Its rules: max 1 request
per second and a User-Agent that names the app - fine for a pilot. If we grow, switch to a
paid geocoder (Google Geocoding API) which is also better at misspellings.
Docs: https://nominatim.org/release-docs/latest/api/Search/

lookup("Doktor Forselius backe 6") ->
  {"address": "Doktor Forselius backe 6, 413 26 Göteborg", "area": "Guldheden",
   "maps_url": "https://www.google.com/maps/search/?api=1&query=..."}
or None if nothing was found.
"""

import os
import re
from functools import lru_cache
from urllib.parse import quote_plus

import requests

NOMINATIM = "https://nominatim.openstreetmap.org/search"
# Photon: also free and OpenStreetMap-based, but tolerates typos ("Forzelius" -> "Forselius").
# Used as a fallback when Nominatim finds nothing. https://photon.komoot.io
PHOTON = "https://photon.komoot.io/api/"
GOTHENBURG = (57.7089, 11.9746)  # bias results towards the firm's area
DEFAULT_CITY = os.environ.get("DEFAULT_CITY", "Göteborg")  # the firm's area, used if no city is said
HEADERS = {"User-Agent": "ai-telefonist/1.0 (small business pilot)"}


def maps_url(address: str) -> str:
    """A link that opens Google Maps (app or web) on the address. No API key needed."""
    return "https://www.google.com/maps/search/?api=1&query=" + quote_plus(address)


@lru_cache(maxsize=256)  # same address twice (during call + after call) = only one lookup
def lookup(query: str) -> dict | None:
    query = (query or "").strip()
    if not query or query == "-":
        return None
    # Add the city unless the customer already said one, so "Storgatan 1" finds the local one
    query = re.sub(r"\b[Dd]r\.?\s", "Doktor ", query)  # "Dr. Forselius backe" -> "Doktor Forselius backe"
    q = query if DEFAULT_CITY.lower() in query.lower() or "," in query else f"{query}, {DEFAULT_CITY}"
    hit = _nominatim(q) or _photon(q)
    if hit and not hit["has_number"]:
        # OpenStreetMap lacks many house numbers. If the street exists and the customer said a
        # number, trust the customer instead of claiming the number doesn't exist.
        said = re.search(r"\b(\d{1,4}\s?[A-Za-z]?)\b", query)
        if said:
            street, _, rest = hit["address"].partition(",")
            full = f"{street} {said.group(1).upper().replace(' ', '')}" + ("," + rest if rest else "")
            hit = {**hit, "address": full, "has_number": True, "maps_url": maps_url(full)}
    return hit


def _format(road, number, postcode, city, area) -> dict | None:
    if not road:
        return None  # matched a whole town or area, not a street address
    street = f"{road} {number or ''}".strip()
    full = ", ".join(p for p in [street, f"{postcode or ''} {city or ''}".strip()] if p)
    return {"address": full, "area": area or city or "", "has_number": bool(number), "maps_url": maps_url(full)}


def _photon(q: str) -> dict | None:
    try:
        r = requests.get(PHOTON, headers=HEADERS, timeout=4, params={
            "q": q, "limit": 1, "lat": GOTHENBURG[0], "lon": GOTHENBURG[1]})
        r.raise_for_status()
        features = r.json().get("features") or []
    except (requests.RequestException, ValueError, AttributeError):
        return None
    if not features:
        return None
    p = features[0].get("properties", {})
    if p.get("countrycode", "SE").upper() != "SE":
        return None
    return _format(p.get("street"), p.get("housenumber"), p.get("postcode"), p.get("city"),
                   p.get("district") or p.get("locality"))


def _nominatim(q: str) -> dict | None:
    try:
        r = requests.get(NOMINATIM, headers=HEADERS, timeout=4, params={
            "q": q, "format": "jsonv2", "addressdetails": 1, "limit": 1,
            "countrycodes": "se", "accept-language": "sv",
        })
        r.raise_for_status()
        hits = r.json()
    except (requests.RequestException, ValueError):
        return None  # the map service is down -> just carry on without checking
    if not hits:
        return None
    a = hits[0].get("address", {})
    return _format(a.get("road") or a.get("pedestrian") or a.get("footway"), a.get("house_number"),
                   a.get("postcode"),
                   a.get("city") or a.get("town") or a.get("village") or a.get("municipality"),
                   a.get("suburb") or a.get("quarter") or a.get("neighbourhood") or a.get("city_district"))
