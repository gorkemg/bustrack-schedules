import unittest

from src.uta_parser import _extract_pdf_links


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


if __name__ == "__main__":
    unittest.main()
