import unittest

from src.madison_parser import build_manifest, extract_schedule_url, parse_route_index
from src.validate_artifacts import validate


def item(css, number, name):
    return f"""<li class="list-icon-item"><div class="list-icon-icon {css}"><span class="button button--route">{number}</span></div>
    <div><a href="/metro/routes-schedules/route-{number.lower()}" class="heading">{name}</a></div></li>"""


INDEX = (
    '<li class="list-icon-item"><div class="list-icon-icon"></div><a class="heading" href="/map.pdf">System Map</a></li>'
    + item("route-rapid-route", "A", "Junction // UW Hospital")
    + item("route-uw-service", "80", "Memorial Union // Eagle Heights")
)
PAGE = "https://www.cityofmadison.com/metro/routes-schedules/route-a"


def route(short_name, long_name):
    return {"route_id": short_name, "route_short_name": short_name, "route_long_name": long_name, "route_color": "EE3124"}


class MadisonParserTests(unittest.TestCase):
    def test_index_lists_only_routes(self):
        index = parse_route_index(INDEX)
        self.assertEqual(list(index), ["A", "80"])
        self.assertEqual(index["A"], {"url": PAGE, "name": "Junction – UW Hospital", "service_type": "Rapid Route"})

    def test_only_the_print_schedule_counts(self):
        help_link = '<a href="/metro/documents/how-to-read-schedule.pdf">How To Read Schedules</a>'
        print_link = '<div class="schedules-print"><a href="/metro/documents/pdf/schedules/38_1.pdf">Print Schedule</a></div>'
        self.assertEqual(extract_schedule_url(help_link + print_link, PAGE), "https://www.cityofmadison.com/metro/documents/pdf/schedules/38_1.pdf")
        self.assertIsNone(extract_schedule_url(help_link, PAGE))

    def test_manifest_is_valid_and_groups_every_route(self):
        routes = [route("A", "Rapid Route A"), route("80", "Route 80"), route("62", "Gammon Extras"), route("99", "Route 99")]
        manifest = build_manifest(routes, parse_route_index(INDEX), {"A": "https://www.cityofmadison.com/A.pdf"})
        validate(manifest, "MADISON")
        self.assertEqual({group["name"]: group["route_ids"] for group in manifest["groupings"]["service_type"]},
                         {"Rapid Route": ["A"], "UW Service": ["80"], "Supplemental Service": ["62"], "Other": ["99"]})
        self.assertEqual(manifest["routes"]["62"]["route_long_name"], "Gammon Extras")
        self.assertIsNone(manifest["routes"]["62"]["schedule_pdf_url"])


if __name__ == "__main__":
    unittest.main()
