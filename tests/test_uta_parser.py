import unittest
from datetime import date
from unittest.mock import patch

import requests

from src.uta_parser import _effective_date, _extract_pdf_links, _fetch_page, _parse_route_index, _process_route


class UTAPdfLinkTests(unittest.TestCase):
    PAGE = "https://www.rideuta.com/Rider-Tools/Schedules-and-Maps/701-Blue-Line"

    def test_fee_schedule_is_never_the_route_map(self):
        html = """
        <a href="/-/media/Files/Rider-Tools/Schedules-and-Maps/Route-701/701Schedule_Apr2026.pdf">Schedule</a>
        <a href="/-/media/Files/About-UTA/UTAFeeSchedule2024.pdf">Fee Schedule</a>
        """
        schedule, route_map = _extract_pdf_links(html, self.PAGE)
        self.assertTrue(schedule.endswith("701Schedule_Apr2026.pdf"))
        self.assertIsNone(route_map)

    def test_fee_schedule_first_does_not_become_the_schedule(self):
        html = """
        <a href="/-/media/Files/About-UTA/UTAFeeSchedule2024.pdf">Fees</a>
        <a href="/-/media/Files/Rider-Tools/Schedules-and-Maps/Route-2/2Schedule.pdf">Schedule</a>
        <a href="/-/media/Files/Rider-Tools/Schedules-and-Maps/Route-2/2Map.pdf">Map</a>
        """
        schedule, route_map = _extract_pdf_links(html, "https://www.rideuta.com/Rider-Tools/Schedules-and-Maps/2-200-South")
        self.assertTrue(schedule.endswith("2Schedule.pdf"))
        self.assertTrue(route_map.endswith("2Map.pdf"))


class UTAServiceChangeTests(unittest.TestCase):
    PAGE = "https://www.rideuta.com/Rider-Tools/Schedules-and-Maps/2-200-South"
    HTML = """
    <a href="/media/Route-2/002schedule_2026Fall.pdf">Map and Schedule (PDF)</a>
    <div class="schedule-changes"><h5>Effective December 6</h5>
    <a href="/media/Route-2/002schedule_2026Winter.pdf">New Schedule</a></div>
    """

    def schedule(self, today, html=None):
        return _extract_pdf_links(html or self.HTML, self.PAGE, today)[0].rsplit("_", 1)[1]

    def test_old_schedule_until_the_day_before_the_change(self):
        self.assertEqual(self.schedule(date(2026, 12, 5)), "2026Fall.pdf")

    def test_new_schedule_from_the_effective_date_and_across_new_year(self):
        self.assertEqual(self.schedule(date(2026, 12, 6)), "2026Winter.pdf")
        self.assertEqual(self.schedule(date(2027, 1, 1)), "2026Winter.pdf")

    def test_unreadable_date_keeps_the_header_schedule(self):
        self.assertEqual(self.schedule(date(2027, 1, 1), self.HTML.replace("December 6", "soon")), "2026Fall.pdf")

    def test_effective_date_uses_the_closest_year(self):
        self.assertEqual(_effective_date("Effective January 3", date(2026, 12, 20)), date(2027, 1, 3))
        self.assertEqual(_effective_date("Effective April 11, 2027", date(2026, 12, 20)), date(2027, 4, 11))
        self.assertIsNone(_effective_date("Effective February 30", date(2027, 1, 1)))


class UTARouteIndexTests(unittest.TestCase):
    INDEX = """<li class="js-route" data-route="F514">
    <a href="/Rider-Tools/Schedules-and-Maps/F514-Jordan-Gateway-Flex" class="schd-link">F514</a>
    <a href="/Rider-Tools/Schedules-and-Maps/F514-Jordan-Gateway-Flex?changes=1" class="sch-change"></a></li>"""
    CURRENT = "https://www.rideuta.com/Rider-Tools/Schedules-and-Maps/F514-Jordan-Gateway-Flex"

    def test_renamed_page_is_found_through_the_index(self):
        pages = {"https://www.rideuta.com/old": "<title>404</title>", self.CURRENT: '<a href="/media/F514schedule.pdf">PDF</a>'}
        route = {"route_id": "1", "route_short_name": "F514", "route_url": "https://www.rideuta.com/old"}
        index = _parse_route_index(self.INDEX)
        self.assertEqual(index, {"F514": self.CURRENT})
        with patch("src.uta_parser._fetch_page", side_effect=lambda _session, url: pages[url]):
            _, entry = _process_route(None, route, index)
            self.assertTrue(entry["schedule_pdf_url"].endswith("/media/F514schedule.pdf"))
            _, entry = _process_route(None, route, {})
            self.assertIsNone(entry["schedule_pdf_url"])


class UTAFetchTests(unittest.TestCase):
    def fetch(self, *results):
        with patch("src.uta_parser.fetch_html", side_effect=results) as fetch, patch("src.uta_parser.time.sleep"):
            return _fetch_page(None, "https://www.rideuta.com/x"), fetch.call_count

    def test_timeouts_are_retried_but_http_errors_are_not(self):
        self.assertEqual(self.fetch(requests.ReadTimeout(), "page"), ("page", 2))
        self.assertEqual(self.fetch(*[requests.ReadTimeout()] * 3), (None, 3))
        self.assertEqual(self.fetch(requests.HTTPError("404")), (None, 1))


if __name__ == "__main__":
    unittest.main()
