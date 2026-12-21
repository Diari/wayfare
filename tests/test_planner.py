"""Planner tests: plans for trips not booked yet. Run: python3 -m unittest discover -s tests"""
import contextlib
import copy
import io
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
CP = ROOT / "plugins" / "wayfare-claude"
FX = ROOT / "tests" / "fixtures" / "planner"
sys.path.insert(0, str(CP / "scripts"))
import hasdata as H  # noqa: E402
import planner as P  # noqa: E402

PLAN = json.loads((CP / "samples" / "plans.sample.json").read_text())["plans"][0]
DAY1 = datetime(2026, 10, 19, 8, 0, tzinfo=timezone.utc)
DAY2 = datetime(2026, 10, 22, 8, 0, tzinfo=timezone.utc)


def fetch_from(folder, change=None):
    base = P.fixture_fetch(str(folder))
    calls = []

    def f(params):
        calls.append(params)
        r = copy.deepcopy(base(params))
        if change:
            change(params, r)
        return r
    f.calls = calls
    return f


def search(plan=PLAN, prev=None, now=DAY1, change=None):
    f = fetch_from(FX, change)
    rec, used = P.search_plan(plan, prev, now, f, lambda place: None)
    return rec, used, f.calls


class Validate(unittest.TestCase):
    def test_sample_is_valid(self):
        self.assertEqual(P.validate([PLAN]), [])

    def test_errors(self):
        bad = copy.deepcopy(PLAN)
        bad["id"] = "Bad Id"
        bad["travellers"]["childrenAges"] = [5, 30]
        bad["flights"]["out"]["from"] = ["Amsterdam"]
        bad["flights"]["back"]["date"] = "2027-06-01"
        bad["flights"]["back"]["arriveBefore"] = "6pm"
        bad["stay"]["checkOut"] = bad["stay"]["checkIn"]
        errs = "\n".join(P.validate([bad]))
        for word in ("id must be", "childrenAges", "IATA", "before flights.out.date", "arriveBefore", "checkOut"):
            self.assertIn(word, errs)


class Search(unittest.TestCase):
    def test_params_for_family(self):
        rec, used, calls = search()
        self.assertEqual(used, 3)
        out = next(c for c in calls if c["engine"] == "google_flights" and c["departure_id"] == "AMS")
        self.assertEqual((out["adults"], out["children"], out["flight_type"]), (2, 2, "one_way"))
        self.assertNotIn("infants_on_lap", out)
        hotel = next(c for c in calls if c["engine"] == "google_hotels")
        self.assertEqual((hotel["children_ages"], hotel["hotel_class"], hotel["free_cancellation"]), ("5,3", "4,5", "true"))
        self.assertEqual(hotel["q"], "hotels near Pueblo Mascarat, Altea")

    def test_pax_ages(self):
        p = copy.deepcopy(PLAN)
        p["travellers"] = {"adults": 1, "childrenAges": [1, 7, 13]}
        self.assertEqual(P.pax(p), {"adults": 2, "children": 1, "infants_on_lap": 1})

    def test_flight_wishes(self):
        rec, _, _ = search()
        out, back = rec["legs"]["out"], rec["legs"]["back"]
        self.assertEqual([o["flights"] for o in out["options"]], [["HV5131"], ["KL1543"]])
        self.assertEqual(out["stats"]["excluded"], {"stops": 1, "late": 1})   # one-stop Iberia, 14:05 Vueling
        self.assertEqual([o["arr"] for o in back["options"]], ["13:00", "15:40"])  # 21:55 is after 18:00
        self.assertEqual((out["cheapest"], back["cheapest"]), (620.0, 590.0))

    def test_next_day_arrival_misses_arrive_before(self):
        o = {"dep": "23:00", "arr": "01:10", "arrNextDay": True, "stops": 0, "airlines": ["X"], "flights": ["X1"]}
        self.assertEqual(P.flight_ok(o, {"arriveBefore": "18:00"}, None), (False, "late"))

    def test_stays(self):
        rec, _, _ = search()
        st = rec["stay"]
        names = [o["name"] for o in st["options"]]
        self.assertEqual(names[0], "Pueblo Mascarat Apartments")        # preferred first, kept without stars
        self.assertNotIn("Hotel Altaya", names)                         # 3 stars
        self.assertEqual(st["stats"]["excluded"], {"stars": 1})
        self.assertIsNone(st["options"][0]["link"])                     # http link dropped
        self.assertEqual(st["cheapest"], 680.0)
        self.assertEqual(rec["total"], 620 + 590 + 680)

    def test_preferred_searched_by_name_when_missing(self):
        def drop_pref(params, r):
            if params["engine"] == "google_hotels" and params["q"].startswith("hotels near"):
                r["properties"] = [h for h in r["properties"] if "Mascarat" not in h["name"]]
        rec, used, calls = search(change=drop_pref)
        named = [c for c in calls if c["engine"] == "google_hotels" and c["q"] == "Pueblo Mascarat Altea"]
        self.assertEqual(len(named), 1)
        self.assertNotIn("hotel_class", named[0])
        self.assertNotIn("free_cancellation", named[0])
        self.assertEqual(used, 4)

    def test_booked_parts_are_not_searched(self):
        p = copy.deepcopy(PLAN)
        p["booked"] = {"out": "f1", "stay": "h1"}
        rec, used, calls = search(plan=p)
        self.assertEqual(used, 1)
        self.assertEqual(list(rec["legs"]), ["back"])
        self.assertIsNone(rec["stay"])
        self.assertEqual(rec["total"], 590.0)


class Alerts(unittest.TestCase):
    def day2(self, change):
        rec1, _, _ = search()
        rec2, _, _ = search(prev=rec1, now=DAY2, change=change)
        return rec2, P.plan_alerts(PLAN, rec2)

    def test_no_alert_on_first_check(self):
        rec, _, _ = search()
        self.assertEqual(P.plan_alerts(PLAN, rec), [])

    def test_flight_drop(self):
        def cheaper(params, r):
            if params.get("departure_id") == "AMS":
                r["best_flights"][0]["price"] = 540
        rec, al = self.day2(cheaper)
        self.assertEqual([a["kind"] for a in al], ["plan_flight_drop"])
        self.assertIn("now EUR 540, was EUR 620", al[0]["detail"])
        self.assertIn("lowest price", al[0]["detail"])
        self.assertTrue(al[0]["link"].startswith("https://www.google.com/travel/flights"))
        self.assertEqual(rec["history"]["out"], [["2026-10-19", 620.0], ["2026-10-22", 540.0]])

    def test_small_drop_is_quiet(self):
        def bit(params, r):
            if params.get("departure_id") == "AMS":
                r["best_flights"][0]["price"] = 605          # 15 < minDropAmount 20
        self.assertEqual(self.day2(bit)[1], [])

    def test_preferred_drop_once(self):
        def pref(params, r):
            if params["engine"] == "google_hotels":
                r["properties"][3]["total_price"]["extracted_lowest"] = 600
        _, al = self.day2(pref)
        self.assertEqual([a["kind"] for a in al], ["plan_pref_drop"])   # not also plan_stay_drop

    def test_no_matching_flights(self):
        def late(params, r):
            if params.get("departure_id") == "ALC":
                for g in ("best_flights", "other_flights"):
                    for o in r.get(g, []):
                        o["flights"][-1]["arrival_airport"]["time"] = "20:30"
        rec, _, _ = search(change=late)
        al = P.plan_alerts(PLAN, rec)
        self.assertEqual([a["kind"] for a in al], ["plan_no_flights"])
        self.assertIn("3 flights found", al[0]["detail"])
        self.assertIsNone(rec["total"])

    def test_same_day_recheck_compares_with_earlier_day(self):
        rec1, _, _ = search()
        rec2, _, _ = search(prev=rec1, now=DAY1.replace(hour=20))
        self.assertEqual(rec2["history"]["out"], [["2026-10-19", 620.0]])
        self.assertEqual(P.plan_alerts(PLAN, rec2), [])


class Due(unittest.TestCase):
    def test_cadence(self):
        rec, _, _ = search()
        self.assertTrue(P.due(PLAN, None, DAY1, None))
        self.assertFalse(P.due(PLAN, rec, DAY1.replace(day=21), None))   # > 60 days away: every 3 days
        self.assertTrue(P.due(PLAN, rec, DAY2, None))
        self.assertTrue(P.due(PLAN, rec, DAY1, 0))
        paused = dict(PLAN, status="paused")
        self.assertFalse(P.due(paused, None, DAY1, 0))
        past = datetime(2027, 6, 14, tzinfo=timezone.utc)
        self.assertFalse(P.due(PLAN, rec, past, 0))


class Reconcile(unittest.TestCase):
    def test_booked(self):
        plans = [copy.deepcopy(PLAN)]
        bookings = [
            {"id": "f1", "type": "flight", "from": "AMS", "to": "ALC", "depart": "2027-06-10T06:45:00+02:00"},
            {"id": "f2", "type": "flight", "from": "ALC", "to": "AMS", "depart": "2027-06-13T10:15:00+02:00", "status": "cancelled"},
            {"id": "h1", "type": "hotel", "checkIn": "2027-06-10", "checkOut": "2027-06-13", "name": "Cap Negret", "city": "Altea"},
        ]
        notes = P.reconcile(plans, bookings)
        self.assertEqual(plans[0]["booked"], {"out": "f1", "stay": "h1"})
        self.assertEqual(plans[0]["status"], "watching")
        self.assertEqual(len(notes), 2)
        bookings[1].pop("status")
        P.reconcile(plans, bookings)
        self.assertEqual(plans[0]["status"], "booked")


class Links(unittest.TestCase):
    def test_booking_url(self):
        q = parse_qs(urlparse(P.booking_url(PLAN)).query)
        self.assertEqual(q["age"], ["5", "3"])
        self.assertEqual((q["group_adults"], q["group_children"]), (["2"], ["2"]))
        self.assertEqual(q["nflt"], ["class=4;class=5"])

    def test_flights_url(self):
        q = parse_qs(urlparse(P.google_flights_url(PLAN, "back")).query)["q"][0]
        self.assertIn("ALC to AMS on 2027-06-13", q)
        self.assertIn("2 children", q)


class Build(unittest.TestCase):
    def test_build_and_page(self):
        rec, _, _ = search()
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "plans.json").write_text(json.dumps({"plans": [PLAN]}))
            (d / "prices.json").write_text(json.dumps({"results": {PLAN["id"]: rec}}))
            (d / "agent.json").write_text(json.dumps({"triggerId": "trig_x"}))
            r = subprocess.run([sys.executable, str(CP / "scripts" / "planner.py"), "build", "--plans", str(d / "plans.json"),
                                "--prices", str(d / "prices.json"), "--agent", str(d / "agent.json"),
                                "--now", "2026-10-19T09:00:00+00:00", "--out-dir", str(d / "out")],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            res = json.loads((d / "out" / "plans-result.json").read_text())
            self.assertEqual(len(res["newPlans"]), 1)
            page = Path(res["newPlans"][0]["page"]).read_text()
            self.assertIn("<title>Wedding in Teulada · plan</title>", page)
            batch = json.loads(Path(res["plans"][0]["batch"]).read_text())
            self.assertEqual([(w["collection"], w["doc_id"]) for w in batch], [("plan", "data"), ("private", "data")])
            data = json.loads(Path(batch[0]["file_path"]).read_text())
            self.assertEqual(data["total"], 1890.0)
            self.assertEqual([L["key"] for L in data["legs"]], ["out", "back"])
            self.assertIn("leave 06:00–12:00", data["legs"][0]["wishes"])
            self.assertNotIn("trig_x", json.dumps(data))        # trigger id only in private/data
            home = json.loads((d / "out" / "home-plans" / "batch.json").read_text())
            self.assertEqual([w["doc_id"] for w in home], ["plans", "plans", "planprices"])
            caps = json.loads((d / "out" / "capabilities-plan.json").read_text())
            self.assertIn({"path": "private", "read": "owner", "write": "owner"}, caps["db"]["rules"])



class SearchErrors(unittest.TestCase):
    def test_error_is_kept_and_shown(self):
        import urllib.error
        rec, _, _ = search()

        def boom(params):
            raise urllib.error.URLError("Tunnel connection failed: 403 Forbidden")
        orig = P.searchapi_get, P.hasdata.get
        P.searchapi_get = P.hasdata.get = boom
        try:
            with tempfile.TemporaryDirectory() as d:
                d = Path(d)
                (d / "plans.json").write_text(json.dumps({"plans": [PLAN]}))
                (d / "prev.json").write_text(json.dumps({"results": {PLAN["id"]: rec}}))
                P.main(["search", "--plans", str(d / "plans.json"), "--previous", str(d / "prev.json"),
                        "--out", str(d / "out.json"), "--every-hours", "0", "--now", "2026-10-22T08:00:00+00:00"])
                out = json.loads((d / "out.json").read_text())[PLAN["id"]]
        finally:
            P.searchapi_get, P.hasdata.get = orig
        self.assertIn("does not allow www.searchapi.io", out["lastError"])
        self.assertEqual(out["total"], rec["total"])                       # last good prices stay
        page = P.plan_page(PLAN, out, DAY2)
        self.assertIn("does not allow", page["error"])
        self.assertIsNone(P.plan_page(PLAN, rec, DAY2)["error"])

    def test_first_check_fails(self):
        rec = {"planId": PLAN["id"], "history": {}, "lastError": "blocked", "lastErrorAt": DAY1.isoformat()}
        page = P.plan_page(PLAN, rec, DAY1)
        self.assertEqual((page["error"], page["total"], page["alerts"]), ("blocked", None, []))


def http_error(code, body):
    return urllib.error.HTTPError("https://x", code, "x", {}, io.BytesIO(json.dumps(body).encode()))


class HasData(unittest.TestCase):
    """The second price provider. Fixtures are trimmed real answers."""
    FX = ROOT / "tests" / "fixtures" / "hasdata"

    def setUp(self):
        self.orig = P.searchapi_get, P.hasdata.get, P.keys.usable

    def tearDown(self):
        P.searchapi_get, P.hasdata.get, P.keys.usable = self.orig

    def fail_with(self, e):
        def f(params):
            raise e
        return f

    def answers(self, params):
        name = "flights.json" if params["engine"] == "google_flights" else "hotels.json"
        return H.answer(json.loads((self.FX / name).read_text()))

    def test_requests(self):
        path, q = H.request(P.flight_params(PLAN, "out", "AMS", "ALC"))
        self.assertEqual(path, "/scrape/google/flights")
        self.assertEqual((q["type"], q["departureId"], q["outboundDate"], q["adults"], q["children"], q["travelClass"]),
                         ("oneWay", "AMS", "2027-06-10", 2, 2, "economy"))
        self.assertNotIn("engine", q)
        path, q = H.request(P.stay_params(PLAN))
        self.assertEqual(path, "/scrape/google/hotels")
        self.assertEqual((q["checkInDate"], q["hotelClass"], q["freeCancellation"], q["children"], q["childrenAges"]),
                         ("2027-06-10", "4,5", "true", 2, "5,3"))
        q = H.request({"engine": "google_flights", "travel_class": "premium_economy", "infants_on_lap": 1})[1]
        self.assertEqual(q, {"travelClass": "premiumEconomy", "infantsOnLap": 1})

    def test_flights_read_like_searchapi(self):
        got = P.parse_flights(self.answers({"engine": "google_flights"}), "AMS", "ALC", "2027-06-10")
        first = got[0]
        self.assertEqual((first["dep"], first["arr"], first["flights"], first["price"], first["googleBest"]),
                         ("06:45", "09:25", ["HV6143"], 464.0, True))        # HasData writes 6:45
        late = next(o for o in got if o["flights"] == ["VY7909"])
        self.assertEqual((late["arr"], late["arrNextDay"]), ("00:10", True))
        self.assertTrue(all(P.HHMM.match(o["dep"]) and P.HHMM.match(o["arr"]) for o in got))

    def test_stays_read_like_searchapi(self):
        got = {o["name"]: o for o in P.parse_stays(self.answers({"engine": "google_hotels"}), 3, None)}
        self.assertEqual((got["Pueblo Mascarat"]["total"], got["Pueblo Mascarat"]["type"]), (511.0, "vacation_rental"))
        self.assertEqual(got["Hotel Boutique Galeon"]["stars"], 3)
        self.assertNotIn("Pierre & Vacances Altea Beach Apartamentos", got)       # no rates

    def run_search(self, *extra, prev=None, now="2026-12-22T08:00:00+00:00"):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "plans.json").write_text(json.dumps({"plans": [PLAN]}))
            (d / "prev.json").write_text(json.dumps({"results": prev or {}}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                P.main(["search", "--plans", str(d / "plans.json"), "--previous", str(d / "prev.json"),
                        "--out", str(d / "out.json"), "--now", now, *extra])
            return json.loads(out.getvalue()), json.loads((d / "out.json").read_text())

    def test_used_when_searchapi_has_no_searches(self):
        calls = []

        def empty(params):
            calls.append(params)
            raise http_error(429, {"error": "You have used all of the searches for the month. Please upgrade."})
        P.searchapi_get, P.hasdata.get = empty, self.answers
        report, out = self.run_search()
        self.assertIsNone(report["error"])
        self.assertEqual(report["source"], "HasData")
        self.assertIn("SearchApi: no searches left", report["fallback"])
        self.assertEqual(len(calls), 1)                      # not asked again in this run
        self.assertEqual(out[PLAN["id"]]["source"], "HasData")
        self.assertIsNotNone(out[PLAN["id"]]["total"])

    def test_searchapi_stays_first(self):
        P.searchapi_get, P.hasdata.get = self.answers, self.fail_with(AssertionError("must not be asked"))
        report, _ = self.run_search()
        self.assertEqual((report["source"], report["fallback"]), ("SearchApi", None))

    def test_both_fail_says_why_for_each(self):
        P.searchapi_get = self.fail_with(http_error(429, {"error": "You have used all of the searches for the month."}))
        P.hasdata.get = self.fail_with(http_error(403, {"message": "no credits"}))
        report, out = self.run_search()
        self.assertEqual(report["error"], "SearchApi: no searches left on this account (HTTP 429). "
                                          "HasData: no searches left on this account (HTTP 403).")
        self.assertEqual(out[PLAN["id"]]["lastError"], report["error"])

    def test_other_errors_are_not_called_out_of_searches(self):
        self.assertEqual(P.why_failed("hasdata", http_error(429, {"message": "Too fast."})), "HasData: HTTP 429, Too fast.")
        self.assertIn("does not allow api.hasdata.com",
                      P.why_failed("hasdata", http_error(403, "request blocked: no rule allows host")))

    def test_no_key_sends_nothing(self):
        P.keys.usable = lambda service: False
        P.searchapi_get = P.hasdata.get = self.fail_with(AssertionError("must not be asked"))
        report, _ = self.run_search()
        self.assertIn("api.hasdata.com", report["error"])

    def test_hasdata_prices_are_checked_every_3_days(self):
        near = datetime(2027, 6, 1, 8, 0, tzinfo=timezone.utc)
        for source, hours, want in (("HasData", 25, False), ("HasData", 72, True), ("SearchApi", 25, True)):
            prev = {"checkedAt": (near - timedelta(hours=hours)).isoformat(), "source": source}
            self.assertEqual(P.due(PLAN, prev, near, None), want, (source, hours))
        prev = {"checkedAt": (near - timedelta(hours=1)).isoformat(), "source": "HasData"}
        self.assertTrue(P.due(PLAN, prev, near, 0))          # "Check prices now" still works


class HotelSearchFixes(unittest.TestCase):
    """A plan must not lose its stay price because one search came back thin."""

    def test_unknown_stars_kept_and_labelled(self):
        def no_class(params, r):
            for h in r.get("properties", []):
                if h["name"] == "Hotel Cap Negret":
                    h.pop("extracted_hotel_class", None); h.pop("hotel_class", None)
        rec, _, _ = search(change=no_class)
        by_name = {o["name"]: o for o in rec["stay"]["options"]}
        self.assertTrue(by_name["Hotel Cap Negret"]["starsUnknown"])
        self.assertFalse(by_name["SH Villa Gadea"]["starsUnknown"])
        self.assertNotIn("Hotel Altaya", by_name)      # a known 3 stars still fails

    def test_unknown_stars_do_not_set_the_price_to_beat(self):
        def cheap_rental(params, r):
            if params["engine"] == "google_hotels" and params["q"].startswith("hotels near"):
                r["properties"].append({"name": "Cheap Loft", "type": "vacation_rental", "total_price": {"extracted_lowest": 100}})
        rec, _, _ = search(change=cheap_rental)
        names = [o["name"] for o in rec["stay"]["options"]]
        self.assertIn("Cheap Loft", names)                      # still listed
        self.assertLess(names.index("Hotel Cap Negret"), names.index("Cheap Loft"))
        self.assertEqual(rec["stay"]["cheapest"], 680.0)        # the preferred stay, not the unrated rental
        self.assertEqual(rec["total"], 620 + 590 + 680)

    def test_unknown_stars_count_when_nothing_else_is_left(self):
        def only_unrated(params, r):
            if params["engine"] == "google_hotels":
                r["properties"] = [{"name": "Cheap Loft", "total_price": {"extracted_lowest": 100}}]
        rec, _, _ = search(change=only_unrated)
        self.assertEqual(rec["stay"]["cheapest"], 100)

    def test_log_names_the_fields_of_an_unpriced_place(self):
        def unpriced(params, r):
            if params["engine"] == "google_hotels":
                r["properties"] = [{"name": "Hotel X", "rate": {"amount": 1}}]
        rec, _, _ = search(change=unpriced)
        self.assertEqual(rec["stay"]["stats"]["searches"][0]["noPriceFields"], ["name", "rate"])

    def test_city_search_when_few_found_nearby(self):
        def few(params, r):
            if params["engine"] == "google_hotels" and params["q"].startswith("hotels near"):
                r["properties"] = r["properties"][:1]
            if params["engine"] == "google_hotels" and params["q"] == "hotels in Altea":
                r["properties"] = [{"name": "Hotel Altea Mar", "extracted_hotel_class": 4, "total_price": {"extracted_lowest": 600}}]
        rec, _, calls = search(change=few)
        self.assertTrue(any(c.get("q") == "hotels in Altea" for c in calls))
        self.assertIn("Hotel Altea Mar", [o["name"] for o in rec["stay"]["options"]])

    def test_no_city_search_when_enough_found(self):
        _, _, calls = search()
        self.assertFalse(any(c.get("q") == "hotels in Altea" for c in calls))

    def test_preferred_without_free_cancellation_is_flagged(self):
        def by_name(params, r):
            if params["engine"] != "google_hotels":
                return
            if params["q"].startswith("hotels near"):
                r["properties"] = [h for h in r["properties"] if "Mascarat" not in h["name"]]
            elif params["q"] == "Pueblo Mascarat Altea":
                r["properties"] = [{"name": "Pueblo Mascarat Apartments", "total_price": {"extracted_lowest": 492}}]
        rec, _, _ = search(change=by_name)
        pref = [o for o in rec["stay"]["options"] if o["preferred"]][0]
        self.assertEqual(pref["total"], 492)
        self.assertTrue(pref["freeCancelUnconfirmed"])
        filtered = [o for o in rec["stay"]["options"] if not o["preferred"]][0]
        self.assertFalse(filtered["freeCancelUnconfirmed"])     # came from the filtered search

    def test_each_search_is_logged_with_unpriced_places(self):
        def unpriced(params, r):
            if params["engine"] == "google_hotels":
                r["properties"] = [{"name": "Pueblo Mascarat Apartments"}]
        rec, _, _ = search(change=unpriced)
        log = rec["stay"]["stats"]["searches"]
        self.assertEqual(log[0]["for"], "near")
        self.assertEqual((log[0]["returned"], log[0]["priced"]), (1, 0))
        self.assertEqual(log[0]["noPrice"], ["Pueblo Mascarat Apartments"])
        self.assertEqual({e["for"] for e in log}, {"near", "city", "preferred"})

    def test_last_seen_and_estimated_total_when_nothing_matches(self):
        first, _, _ = search()
        def none(params, r):
            if params["engine"] == "google_hotels":
                r["properties"] = []
        later = DAY2
        rec, _, _ = search(prev=first, now=later, change=none)
        self.assertIsNone(rec["total"])
        page = P.plan_page(PLAN, rec, later)
        self.assertEqual(page["stay"]["lastSeen"], {"date": DAY1.date().isoformat(), "price": 680.0})
        self.assertEqual(page["estimatedTotal"], 620 + 590 + 680)
        self.assertEqual(P.index_entry(page, None)["estimatedTotal"], 620 + 590 + 680)
        alert = [a for a in page["alerts"] if a["kind"] == "plan_no_stays"][0]
        self.assertIn("Last price seen: EUR 680", alert["detail"])
        self.assertIn("No places with a price", alert["detail"])
        self.assertEqual(len(rec["history"]["total"]), 1)       # the estimate is never stored as history

    def test_no_estimate_while_a_stay_matches(self):
        rec, _, _ = search()
        page = P.plan_page(PLAN, rec, DAY1)
        self.assertIsNone(page["estimatedTotal"])
        self.assertIsNone(page["stay"]["lastSeen"])

    def test_check_due_despite_a_later_start_last_time(self):
        last = datetime(2026, 10, 27, 6, 23, tzinfo=timezone.utc)
        rec = {"checkedAt": last.isoformat()}
        self.assertTrue(P.due(PLAN, rec, datetime(2026, 10, 30, 6, 21, tzinfo=timezone.utc), None))    # 2 min short of 72 h
        self.assertFalse(P.due(PLAN, rec, datetime(2026, 10, 29, 6, 21, tzinfo=timezone.utc), None))   # a day early


class StayFallback(unittest.TestCase):
    def test_relax_filters_when_empty(self):
        def empty_with_filters(params, r):
            if params["engine"] == "google_hotels" and ("free_cancellation" in params or "hotel_class" in params) \
                    and params["q"].startswith("hotels near"):
                r["properties"] = []
        rec, used, calls = search(change=empty_with_filters)
        hotel_calls = [c for c in calls if c["engine"] == "google_hotels"]
        self.assertEqual(len(hotel_calls), 3)
        self.assertNotIn("hotel_class", hotel_calls[-1])
        self.assertEqual(rec["stay"]["stats"]["relaxed"], ["free cancellation", "stars"])
        names = [o["name"] for o in rec["stay"]["options"]]
        self.assertNotIn("Hotel Altaya", names)            # stars still checked on each result
        page = P.plan_page(PLAN, rec, DAY1)
        self.assertTrue(any("check each place" in w for w in page["stay"]["wishes"]))

    def test_live_price_fields(self):
        resp = {"properties": [{"name": "Hotel X", "extracted_hotel_class": 4,
                                "total_price": {"price": "€ 735", "extracted_price": 735},
                                "price_per_night": {"price": "€ 245", "extracted_price": 245}}]}
        o = P.parse_stays(resp, 3, None)[0]
        self.assertEqual((o["total"], o["perNight"]), (735.0, 245.0))


if __name__ == "__main__":
    unittest.main()
