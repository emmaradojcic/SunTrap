"""
Import building footprints and outdoor spots for Dublin city centre
from OpenStreetMap, using the Overpass API.

Usage:
    python manage.py import_osm            # uses the cached download if there is one
    python manage.py import_osm --refresh  # downloads fresh data from Overpass
    python manage.py import_osm --clear    # removes previously imported data first

Map data © OpenStreetMap contributors, available under the ODbL.
"""
import json
import re
from collections import Counter
from pathlib import Path

import requests
from django.conf import settings
from django.contrib.gis.geos import GEOSException, Point, Polygon
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from shade.models import Building, Spot

# The main Overpass server is often busy, so fall back to public mirrors
OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]

# Demo area: Temple Bar and Dublin 2, roughly O'Connell Bridge to St Stephen's Green.
# Order is (south, west, north, east), which is what Overpass expects.
BBOX = (53.3360, -6.2700, 53.3490, -6.2480)

METRES_PER_LEVEL = 3.0
DEFAULT_HEIGHT_M = 12.0  # about four storeys, typical for Dublin city centre

CACHE_DIR = Path(settings.BASE_DIR) / "data" / "raw"

BUILDINGS_QUERY = """
[out:json][timeout:180];
way["building"]({s},{w},{n},{e});
out tags geom;
"""

SPOTS_QUERY = """
[out:json][timeout:180];
(
  nwr["amenity"~"^(pub|bar|cafe|restaurant)$"]["outdoor_seating"="yes"]({s},{w},{n},{e});
  nwr["beer_garden"="yes"]({s},{w},{n},{e});
  node["amenity"="bench"]({s},{w},{n},{e});
  way["leisure"~"^(park|garden)$"]["name"]({s},{w},{n},{e});
);
out tags center;
"""


def parse_number(value):
    """Pull the first number out of an OSM tag like '12', '12 m' or '12;14'."""
    if not value:
        return None
    match = re.search(r"\d+(\.\d+)?", value.replace(",", "."))
    return float(match.group()) if match else None


def estimate_height(tags):
    """Return (height in metres, how it was worked out)."""
    height = parse_number(tags.get("height"))
    if height and height > 0:
        return height, "tag"

    levels = parse_number(tags.get("building:levels"))
    if levels and levels > 0:
        roof_levels = parse_number(tags.get("roof:levels")) or 0
        return (levels + roof_levels) * METRES_PER_LEVEL, "levels"

    return DEFAULT_HEIGHT_M, "default"


def way_to_polygon(element):
    """Turn an Overpass way (with geometry) into a valid GEOS Polygon, or None."""
    coords = [(pt["lon"], pt["lat"]) for pt in element.get("geometry", [])]
    if len(coords) < 4 or coords[0] != coords[-1]:
        return None  # not a closed ring

    try:
        polygon = Polygon(coords, srid=4326)
    except (GEOSException, ValueError, TypeError):
        return None

    if not polygon.valid:
        # buffer(0) is a standard trick for fixing self-touching rings
        polygon = polygon.buffer(0)
        if polygon.empty or polygon.geom_type != "Polygon":
            return None

    return polygon


def element_point(element):
    """Location of a node, or the centre point of a way."""
    if element["type"] == "node":
        lat, lon = element["lat"], element["lon"]
    elif "center" in element:
        lat, lon = element["center"]["lat"], element["center"]["lon"]
    else:
        return None
    return Point(lon, lat, srid=4326)


def spot_osm_id(element):
    """
    OSM node and way IDs come from separate sequences, so the same number can
    be both a node and a way. Ways are stored as negative IDs to keep them unique.
    """
    return element["id"] if element["type"] == "node" else -element["id"]


def spot_category(tags):
    if tags.get("amenity") == "bench":
        return "bench"
    if tags.get("leisure") in ("park", "garden"):
        return "park"
    if tags.get("amenity") in ("pub", "bar") or tags.get("beer_garden") == "yes":
        return "beer_garden"
    return "terrace"


class Command(BaseCommand):
    help = "Import Dublin city centre buildings and outdoor spots from OpenStreetMap."

    def add_arguments(self, parser):
        parser.add_argument("--refresh", action="store_true", help="Download fresh data from Overpass.")
        parser.add_argument("--clear", action="store_true", help="Delete previously imported data first.")

    def handle(self, *args, **options):
        buildings_data = self.fetch("osm_buildings", BUILDINGS_QUERY, options["refresh"])
        spots_data = self.fetch("osm_spots", SPOTS_QUERY, options["refresh"])

        with transaction.atomic():
            if options["clear"]:
                self.clear_imported()
            self.import_buildings(buildings_data)
            self.import_spots(spots_data)

        self.stdout.write(self.style.SUCCESS("Import finished."))

    def fetch(self, name, query, refresh):
        """Download from Overpass, or reuse the cached copy so the demo works offline."""
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path = CACHE_DIR / f"{name}.json"

        if path.exists() and not refresh:
            self.stdout.write(f"Using cached {path.name}")
            return json.loads(path.read_text(encoding="utf-8"))

        south, west, north, east = BBOX
        body = {"data": query.format(s=south, w=west, n=north, e=east)}
        errors = []

        for url in OVERPASS_URLS:
            self.stdout.write(f"Downloading {name} from {url} (this can take a minute)...")
            try:
                response = requests.post(
                    url,
                    data=body,
                    headers={"User-Agent": "SunTrap student project (TU Dublin)"},
                    timeout=200,
                )
                response.raise_for_status()
                data = response.json()
            except (requests.RequestException, ValueError) as exc:
                self.stdout.write(self.style.WARNING(f"  Failed: {exc}. Trying next server."))
                errors.append(f"{url}: {exc}")
                continue

            path.write_text(json.dumps(data), encoding="utf-8")
            return data

        raise CommandError("All Overpass servers failed:\n" + "\n".join(errors))

    def clear_imported(self):
        deleted_buildings, _ = Building.objects.filter(osm_id__isnull=False).delete()
        # Only remove imported spots, never ones users added themselves
        deleted_spots, _ = Spot.objects.filter(osm_id__isnull=False, created_by__isnull=True).delete()
        self.stdout.write(f"Cleared {deleted_buildings} buildings and {deleted_spots} spots.")

    def import_buildings(self, data):
        imported, skipped = 0, 0
        sources = Counter()

        for element in data.get("elements", []):
            if element.get("type") != "way":
                continue

            footprint = way_to_polygon(element)
            if footprint is None:
                skipped += 1
                continue

            tags = element.get("tags", {})
            height_m, source = estimate_height(tags)

            Building.objects.update_or_create(
                osm_id=element["id"],
                defaults={
                    "name": tags.get("name", ""),
                    "footprint": footprint,
                    "height_m": round(height_m, 1),
                    "height_source": source,
                },
            )
            imported += 1
            sources[source] += 1

        self.stdout.write(f"Buildings: {imported} imported, {skipped} skipped (invalid geometry).")
        self.stdout.write(
            f"  Heights: {sources['tag']} from height tag, "
            f"{sources['levels']} from floor count, {sources['default']} default estimate."
        )

    def import_spots(self, data):
        imported, skipped = 0, 0
        categories = Counter()

        for element in data.get("elements", []):
            tags = element.get("tags", {})
            location = element_point(element)
            category = spot_category(tags)
            name = tags.get("name") or ("Bench" if category == "bench" else None)

            if location is None or not name:
                skipped += 1
                continue

            Spot.objects.update_or_create(
                osm_id=spot_osm_id(element),
                defaults={
                    "name": name,
                    "category": category,
                    "location": location,
                    "description": "Imported from OpenStreetMap",
                },
            )
            imported += 1
            categories[category] += 1

        self.stdout.write(f"Spots: {imported} imported, {skipped} skipped (no name or location).")
        self.stdout.write("  " + ", ".join(f"{count} {cat}" for cat, count in categories.items()))