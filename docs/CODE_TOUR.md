# Code tour

Where each feature lives: feature → file → function → what it does.
Search for the function name (Ctrl+Shift+F in VS Code) to jump straight to it.

## Walking routes (quickest vs sunniest)

| Step | File | Function | What it does |
|---|---|---|---|
| API endpoint | `shade/views.py` | `RouteView.get` | `GET /api/route/?points=lon,lat;lon,lat&mode=quickest\|sunniest&at=...`. Turns a `RoutingError` into a 400. |
| Read the points | `shade/views.py` | `parse_waypoints` | Splits `points` into `(lon, lat)` pairs, checks they're numbers and inside County Dublin (400 if not). |
| Plan the route | `shade/services.py` | `walking_route` | Checks the input (2–10 points, not all the same place, under ~6 km), snaps points to streets, runs `pgr_dijkstra` for each leg, joins the legs into one line. |
| Snap to the street | `shade/services.py` | `_nearest_junction` | Finds the nearest walkway with the `<->` index operator and takes its closer end. |
| Street costs | `shade/services.py` | `_edges_sql` | Edge list for pgRouting. Sunniest mode: cost = length + 2 × metres in shadow. |
| Sunshine numbers | `shade/services.py` | `stroll_sunshine` | How much of the finished route is in the sun. |

**Errors:** problems we can explain (same start and end, too far, no route found) raise
`RoutingError` in `services.py`, and `RouteView` sends it back as a 400 with a message.
Tests: `RouteValidationTests` in `shade/tests.py`.

## Checking incoming data (spots and strolls)

| Step | File | Function | What it does |
|---|---|---|---|
| GeoJSON shape | `shade/serializers.py` | `GeoJSONFeatureInputMixin.to_internal_value` | Before the GeoJSON library unpacks a Feature, checks `properties` is an object and `geometry` exists. Otherwise a 400 (the library would crash with a 500). |
| Spot fields | `shade/serializers.py` | `SpotSerializer.validate_name`, `validate_location` | Name not blank. Location is a Point inside County Dublin. |
| Stroll path | `shade/serializers.py` | `validate_stroll_path` | A LineString in Dublin, 20 m to 10 km long. Shared by saved strolls and `/api/strolls/check/`. |

Tests: `SpotInputTests` in `shade/tests.py`.
