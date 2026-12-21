"""HasData as a second source of Google Flights and Google Hotels prices.

The planner speaks SearchApi's language. This module translates a SearchApi
request into a HasData one (https://docs.hasdata.com) and the answer back, so
the planner reads both the same way.

Key: see keys.py. HasData takes it in the `x-api-key` header.
Cost: a flight search is 15 credits, a hotel search 10; the free plan has
1,000 credits a month.
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from typing import Any

import keys

HOST = "api.hasdata.com"
PATHS = {"google_flights": "/scrape/google/flights", "google_hotels": "/scrape/google/hotels"}
VALUES = {"flight_type": {"one_way": "oneWay", "round_trip": "roundTrip"},
          "travel_class": {"premium_economy": "premiumEconomy", "first_class": "first"}}
NAMES = {"flight_type": "type"}
SHORT_HOUR = re.compile(r"(^|\s)(\d:\d{2})$")


def camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(w.capitalize() for w in rest)


def snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def request(params: dict) -> tuple[str, dict]:
    """(path, query) for a SearchApi-style request."""
    q = {NAMES.get(k, camel(k)): VALUES.get(k, {}).get(v, v) for k, v in params.items() if k != "engine"}
    if params.get("children_ages"):     # HasData wants the number of children too
        q["children"] = len(str(params["children_ages"]).split(","))
    return PATHS[params["engine"]], q


def answer(v: Any, key: str = "") -> Any:
    """HasData's answer with SearchApi's field names and time format."""
    if isinstance(v, dict):
        return {snake(k): answer(x, k) for k, x in v.items()}
    if isinstance(v, list):
        return [answer(x, key) for x in v]
    if key == "time" and isinstance(v, str):
        return SHORT_HOUR.sub(r"\g<1>0\2", v)       # "6:45" -> "06:45"
    if key == "type" and v == "vacation rental":
        return "vacation_rental"
    return v


def get(params: dict, timeout: float = 90.0) -> dict:
    path, q = request(params)
    headers = {"Accept": "application/json"}
    key = keys.get("hasdata")
    if key:
        headers["x-api-key"] = key
    url = f"https://{HOST}{path}?" + urllib.parse.urlencode(q)
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
        return answer(json.loads(r.read().decode()))
