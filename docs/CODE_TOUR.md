# Code tour

Where each feature lives: feature → file → function → what it does.
Search for the function name (Ctrl+Shift+F in VS Code) to jump straight to it.

## API design rules

The same rules for every endpoint (also written at the top of `shade/views.py`):

1. Collections are plural nouns: `spots/`, `strolls/`, `routes/`. `sun/` is singular because there's one sun.
2. Sending a **shape** (a line or several points)? It's **GeoJSON in a JSON body, with POST**, checked by a
   serializer (`routes/`, `strolls/check/`). Just **a point, a map box or a time**? **Query parameters, with GET**.
3. The time is always the `?at=` query parameter, e.g. `?at=2027-06-21T15:00`.
4. All spatial queries run in PostGIS (database level) and are exposed through DRF endpoints (API level).
   Full list with "try it out" at `/api/docs/`.
5. Queries are written with the GeoDjango ORM, not raw SQL. The only exceptions are pgRouting's
   functions (`pgr_dijkstra`, `pgr_drivingDistance`, `pgr_connectedComponents`), which Django has no equivalent for.

## API documentation (Swagger)

| Step | File | Function / class | What it does |
|---|---|---|---|
| Swagger page | `suntrap/urls.py` | `SpectacularSwaggerView` | Interactive docs at `/api/docs/`, built from the schema at `/api/schema/`. |
| Inputs | `shade/serializers.py` | `...QuerySerializer`, `RouteRequestSerializer`, `StrollCheckSerializer` | The same serializers that check input also describe it in Swagger. |
| Outputs | `shade/schema.py` | `SunDaySerializer`, `ShadowCollectionSerializer`, `RouteResponseSerializer`, ... | Describe each calculation's answer field by field, plus `BAD_INPUT` for 400s. |
| Linking them | `shade/views.py`, `shade/auth_views.py` | `@extend_schema(parameters=..., request=..., responses=...)` | Tells drf-spectacular which shape each endpoint takes and returns. |
| Keeping docs honest | `shade/tests.py` | `ResponseShapeTests` | Real responses must have exactly the documented fields, and the schema must build. |

## Shadows, sunny spots and nearest sunshine (GeoDjango ORM)

| Step | File | Function | What it does |
|---|---|---|---|
| Shadows as a QuerySet | `shade/services.py` | `building_shadows` | Annotates every building with `shadow` = `ConvexHull(CollectPair(footprint, Translate(footprint, dx, dy)))` in EPSG:2157. Shift = height / tan(elevation), max 400 m, away from the sun. |
| Shadows on the map | `shade/services.py` | `shadow_features` | `building_shadows(sun)` near the map area (`footprint__bboverlaps`, the `&&` index operator), turned into GeoJSON by PostGIS (`AsGeoJSON`). Same QuerySet as the sun check, so drawn shadows and shaded spots always agree. Endpoint: `ShadowsView.get`. |
| Sun ray | `shade/services.py` | `sun_ray_offset` | A line from each spot towards the sun, as long as the longest possible shadow. Only buildings crossing it can shade the spot. |
| In sun or shade? | `shade/services.py` | `spots_in_sun` | `in_sun = ~Exists(buildings that cross the sun ray AND whose shadow covers the spot AND that aren't the spot's own building)`. The sun-ray test uses the GiST index on footprints. |
| Nearest sunny | `shade/services.py` | `nearest_sunny_spots` | `spots_in_sun(...).filter(in_sun=True, location_itm__dwithin=(here, D(m=radius)))`, `.annotate(distance=Distance(...))`, ordered by distance: ST_DWithin + ST_Distance. |
| Sunshine along a walk | `shade/services.py` | `stroll_sunshine` | One query on `building_shadows`: shadows touching the walk, merged (`Union`), intersected with the walk (`Intersection`), line parts kept (`CollectionExtract`). Its length (in metres) is the shaded part. Used by `strolls/{id}/sunshine/`, `strolls/check/` and every route. |
| Missing PostGIS functions | `shade/geofuncs.py` | `Buffer`, `ConvexHull`, `CollectPair`, `CollectionExtract`, `MakeLine` | Tiny `GeoFunc` classes, so ST_Buffer, ST_ConvexHull, ST_Collect, ST_CollectionExtract and ST_MakeLine work in QuerySets. |
| Output | `shade/serializers.py` | `SunnySpotSerializer`, `NearestSpotSerializer` | Same GeoJSON as `/api/spots/` (`SpotSerializer`) plus `in_sun` / `distance_m`. |
| Endpoints | `shade/views.py` | `SpotViewSet.sunny`, `SpotViewSet.nearest_sunny` | Check the query, get the sun, run the QuerySet, serialize, add `sun` (and `summary`). |

Speed on the real data (406 spots): `spots/sunny/` went from about 1.1 s to about 0.18 s, because each spot only
checks buildings between it and the sun instead of every shadow on the map.
Tests: `SunPositionTests`, `SpotsInSunTests`, `NearestSunnyTests`, `CourtyardTests`, `SunnySpotsEndpointTests`,
`ShadowFeaturesTests`, `StrollSunshineTests`, `StrollSunshineDetailTests` in `shade/tests.py`.

## Walking area ("where can I get to in 5 minutes?")

| Step | File | Function | What it does |
|---|---|---|---|
| Front end | `shade/static/shade/js/map.js` | `findWalkArea` | After you drop a pin, the "Walking area" menu (5/10/15 min) fetches the area, draws it as a dashed yellow shape, and says how many spots in it are sunny. |
| Endpoint | `shade/views.py` | `SpotViewSet.within_walk` | `GET /api/spots/within-walk/?lat=&lon=&minutes=&at=`, checked by `WalkAreaQuerySerializer` (minutes 1–15). |
| Reachable streets | `shade/services.py` | `walk_area` | Snaps the pin to a junction (`_nearest_junction`), then **`pgr_drivingDistance`** finds every junction within minutes × 80 m along the streets. |
| The area | `shade/services.py` | `walk_area` | ORM: the streets between those junctions, each widened by 30 m with **`ST_Buffer`** (`Buffer` in `geofuncs.py`) and merged with `Union`. Buffering each street and then merging is about 30× faster than merging first (0.35 s against 10 s for 10 minutes). |
| Spots inside | `shade/services.py` | `spots_in_walk_area` | `spots_in_sun(...)` filtered with `location__intersects=area` (ST_Intersects). |
| Shared output | `shade/views.py` | `sunny_collection` | Same GeoJSON and summary as `spots/sunny/`. |

Tests: `WalkAreaTests` in `shade/tests.py`.

## Walking routes (quickest vs sunniest)

| Step | File | Function | What it does |
|---|---|---|---|
| Front end | `shade/static/shade/js/map.js` | `fetchRoute` | Sends the clicked points as a GeoJSON MultiPoint to the API. |
| API endpoint | `shade/views.py` | `RouteView.post` | `POST /api/routes/?at=...` with `{"waypoints": MultiPoint, "mode": "quickest"\|"sunniest"}`. Turns a `RoutingError` into a 400. |
| Check the input | `shade/serializers.py` | `RouteRequestSerializer` | Waypoints must be a MultiPoint of 2–10 points inside County Dublin, and mode one of the two. Otherwise a 400. |
| Plan the route | `shade/services.py` | `walking_route` | Checks the input (2–10 points, not all the same place, under ~6 km), snaps points to streets, runs `pgr_dijkstra` for each leg, joins the legs into one line. |
| Main network only | `shade/services.py` | `mark_main_network` | `pgr_connectedComponents` finds which junctions are joined up. Walkways in the biggest piece get `in_main_network=True`, and small unconnected bits (e.g. corridors inside buildings) get `False`. Run by `import_osm` and by migration `0003`. |
| Snap to the street | `shade/services.py` | `_nearest_junction` | ORM: the nearest walkway **in the main network** comes first with `GeometryDistance` (the `<->` index operator), `Distance` checks it's within 250 m, then the closer end is used. |
| Shadows for routing | `shade/services.py` | `walking_route` | Sunniest mode: the `building_shadows()` QuerySet is turned into SQL (`.query.sql_with_params()`) and saved to an indexed temporary table, `route_shadows`, once per request. |
| Street costs | `shade/services.py` | `_edges_sql` | Edge list for pgRouting. Sunniest mode: cost = length + 2 × metres in shadow. |
| Shortest path | `shade/services.py` | `walking_route` | `pgr_dijkstra` for each leg. **The only raw SQL left**: pgRouting isn't part of Django and only takes the network as an SQL text query. |
| Sunshine numbers | `shade/services.py` | `stroll_sunshine` | How much of the finished route is in the sun. |

**Errors:** problems we can explain (same start and end, too far, no route found) raise
`RoutingError` in `services.py`, and `RouteView` sends it back as a 400 with a message.
Tests: `RoutingTests` (quickest goes via the shaded street, sunniest detours into the sun), `RouteValidationTests`,
`WalkingRouteTests` (night, and the endpoint) and `UnconnectedCorridorTests` (a click next to an unconnected corridor still gets a route) in `shade/tests.py`.

## Checking incoming data (spots and strolls)

| Step | File | Function | What it does |
|---|---|---|---|
| GeoJSON shape | `shade/serializers.py` | `GeoJSONFeatureInputMixin.to_internal_value` | Before the GeoJSON library unpacks a Feature, checks `properties` is an object and `geometry` exists. Otherwise a 400 (the library would crash with a 500). |
| Spot fields | `shade/serializers.py` | `SpotSerializer.validate_name`, `validate_location` | Name not blank. Location is a Point inside County Dublin. |
| Stroll path | `shade/serializers.py` | `validate_stroll_path` | A LineString in Dublin, 20 m to 10 km long. Shared by saved strolls and `/api/strolls/check/`. |

| Query parameters | `shade/serializers.py` | `AtQuerySerializer`, `AreaQuerySerializer`, `NearestSunnyQuerySerializer`, `SpotListQuerySerializer` | Check `?at=`, `?bbox=`, `?lat=&lon=&radius=&limit=` and `?category=`. Swagger reads its parameter list from these too. |
| Map box | `shade/serializers.py` | `BBoxField` | Turns `west,south,east,north` into four numbers. The box must be the right way round and no bigger than 0.1°. |
| Using them | `shade/views.py` | `validated_query` | One helper every view calls: run the serializer on `request.query_params`, 400 if anything's wrong. |

Tests: `SpotInputTests`, `QueryParameterTests`, `ValidationTests`, `SpotPermissionTests` and `SecurityTests`
(CSRF, login rate limit, password rules) in `shade/tests.py`.

## Errors

| Kind | File | Function | What the caller gets |
|---|---|---|---|
| Bad input | serializers (above) | `ValidationError` | 400, `{"field": ["message"]}` |
| Problem we can explain | `shade/services.py` → `shade/views.py` | `RoutingError` → `RouteView.post` | 400, `{"detail": "message"}` |
| Anything unexpected | `shade/errors.py` | `api_exception_handler` (set as `EXCEPTION_HANDLER` in `suntrap/settings.py`) | 500, `{"detail": "Something went wrong..."}`. Full traceback goes to `docker compose logs web`, never to the caller. |
| Unknown `/api/` address | `shade/errors.py` | `not_found`, `server_error` (`handler404`/`handler500` in `suntrap/urls.py`) | JSON 404/500 for `/api/...`. Normal pages keep Django's HTML pages. |

Tests: `ErrorResponseTests` in `shade/tests.py`.

## Responsive layout

| Screen | File | Where | What it does |
|---|---|---|---|
| Desktop | `shade/static/shade/css/map.css` | `.panel` | Floating panel, bottom-left, over a full-screen map. |
| Phone, portrait | `map.css` | `@media (max-width: 640px)` | Map on top, panel underneath (stacked). |
| Phone, landscape | `map.css` | `@media (max-height: 500px) and (orientation: landscape)` | Slim, compact sidebar on the left, full height. The drawing banner centres over the map. |
| Hide/show panel | `map.css` + `shade/static/shade/js/map.js` | `.panel-collapsed`, `setPanelOpen` | Phones only: "Hide controls" gives the map the whole screen, "Show controls" brings the panel back. `map.invalidateSize()` makes Leaflet re-measure the map. |

## Installable app (PWA)

| Part | File | Where | What it does |
|---|---|---|---|
| Manifest | `shade/templates/shade/manifest.webmanifest` | served at `/manifest.webmanifest` (`suntrap/urls.py`) | Name, start page, colours and icons, so phones can install Sun Trap. A template so icon links get versioned static names. |
| Icons | `shade/static/shade/icons/` | linked from the manifest and `map.html` | 192 and 512 px (Android), a maskable 512 (safe inside Android's circle crop), 180 px for iPhone, 32 px favicon. |
| Service worker | `shade/templates/shade/sw.js` | served at `/sw.js`, no-cache | Pre-caches the page's CSS/JS/icons and the offline page. Pages: network first, offline page if there's no connection. Versioned static files: cache first. Leaflet/Bootstrap/fonts: cached copy, refreshed in the background. The API is never cached (sun and shadows change with time). |
| Offline page | `shade/templates/shade/offline.html` | `/offline/` | "You're offline", reloads by itself when the connection is back. |
| Install link | `map.js` | "Installable app" section | Shows "Install app" when Chrome/Edge/Android fire `beforeinstallprompt`; on iPhone it shows the Share → Add to Home Screen steps. Firefox doesn't support the event, so the link stays hidden there. |
| Sun near me | `map.js` | "Sun near me" section | `navigator.geolocation` puts the pin where the phone is, sets the time to now and lists the nearest sunshine. Outside the demo area it says how far away you are. |

Tests: `InstallableAppTests` in `shade/tests.py`.

## Weather ("is it actually sunny?")

Shadows say where the sun *could* reach; the weather says whether clouds let it through.

| Part | File | Where | What it does |
|---|---|---|---|
| Forecast | `shade/weather.py` | `day_forecast`, `weather_at` | Asks Open-Meteo for the day's hourly `cloud_cover` and `sunshine_duration` for Dublin. Saved in Django's cache for 30 minutes (5 if Open-Meteo failed), so every visitor and slider move shares one call. Dates outside about 3 months back to 2 weeks ahead aren't requested at all. |
| Endpoint | `shade/views.py` | `WeatherView` → `/api/weather/?at=` | The whole day plus `this_hour`. If there's no forecast it still answers 200 with `available: false` and a `message`, because the map works without it. |
| Response shape | `shade/schema.py` | `WeatherSerializer` | What Swagger shows. |
| Map | `map.js` | "Weather" section: `loadWeather`, `showWeather`, `paintClouds` | Fetched once per date. Moving the slider looks up the hour: a line like "Overcast (100% cloud), so little direct sun this hour", "if the clouds part" on the spot count, and a strip of hourly cloud under the slider. |

Tests: `WeatherTests` in `shade/tests.py` (Open-Meteo is replaced with `mock.patch`, so they never need the internet).

## A spot's sun times ("when is it sunny here today?")

| Part | File | Where | What it does |
|---|---|---|---|
| Sunny windows | `shade/services.py` | `spot_sun_windows` | Runs the map's own check (`spots_in_sun`, for one spot) every 10 minutes from sunrise to sunset and joins sunny checks in a row into windows like 13:10–15:40. Cached for a day; the cache key includes the spot's position, so moving a spot works it out again. A summer day takes about 0.6 s the first time. |
| Cloud for each window | `shade/weather.py` | `weather_for_windows` | Average cloud cover over the window (weighted by how much of each hour it covers) and the forecast minutes of sunshine. |
| Endpoint | `shade/views.py` | `SpotViewSet.sun_times` → `/api/spots/{id}/sun-times/?date=` | Windows, total sunny minutes, and whether a forecast was available. |
| Popup | `map.js` | `loadSunTimes`, `sunTimesHtml` | When a spot's popup opens, fetches its times for the chosen day and shows "Sun today: 13:10–15:40 ☀️ Clear skies". Answers are kept in the browser per spot, day and position. |

Tests: `SunTimesTests` in `shade/tests.py`.

## Sun reminders ("tell me when it's sunny there")

| Part | File | Where | What it does |
|---|---|---|---|
| Model | `shade/models.py` | `SunAlert` (migration `0004_sunalert`) | A user watching a spot. One per user and spot (`UniqueConstraint`), up to 20 each. Deleted with the spot or the user. |
| API | `shade/views.py` | `SunAlertViewSet` → `/api/alerts/` | List, add (`{"spot": 12}`), remove. Logged in only, and you only see your own (others' are a 404). No editing: a reminder is on or off. |
| Validation | `shade/serializers.py` | `SunAlertSerializer.validate_spot` | "You already have a reminder for this spot", and the limit of 20. |
| Today's times | `shade/views.py` | `SunAlertViewSet.upcoming` → `/api/alerts/upcoming/?date=` | Every watched spot's sunny windows with the forecast, in one request (each spot's day is cached). |
| Popup button | `map.js` | `remindButtonHtml`, `toggleReminder` | "Remind me when it's sunny" / "Reminders on · Stop". Asks for notification permission on the tap that turns it on (browsers only allow asking then). Logged out, it opens the login dialog. |
| Timers and notifications | `map.js` | `loadReminders`, `scheduleReminder`, `notifySun` | Sets a timer for 15 minutes before each window, skipping windows the forecast says will get no sunshine. The notification goes through the service worker (`registration.showNotification`), which Android needs. Each window is announced once (remembered in `localStorage`). Reloaded every 30 minutes for a new day and fresher forecasts. Works while Sun Trap is open, in a tab or installed; it can't wake a closed app (that would need Web Push and a server-side scheduler). |
| Panel list | `map.html`, `map.js` | "Sun reminders" section | Each watched spot with "next sun 13:10 (mostly cloudy)", "sunny now until 15:40" or "no more sun today", and Stop. Clicking a name flies to the spot and opens its popup. |
| Tapping a notification | `shade/templates/shade/sw.js` | `notificationclick` | Brings Sun Trap to the front, or opens it. |

Tests: `SunAlertTests` in `shade/tests.py`.

## Production setup

| What | File | Where | What it does |
|---|---|---|---|
| Secrets and per-machine settings | `suntrap/settings.py` | `SECRET_KEY`, `DEBUG`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` | All come from environment variables (`.env`, never committed). `.env.example` lists them. |
| Static files | `suntrap/settings.py` | `WhiteNoiseMiddleware`, `STATIC_ROOT`, `STORAGES` | With `DEBUG` off, WhiteNoise serves the CSS, JS and images, compressed and with fingerprinted names so browsers cache them. |
| HTTPS security | `suntrap/settings.py` | the `if not DEBUG:` block at the end | HTTPS-only cookies, redirect to https://, HSTS. `SECURE_PROXY_SSL_HEADER` trusts Caddy's `X-Forwarded-Proto` header. |
| Logs | `suntrap/settings.py` | `LOGGING` | Everything goes to the console, so `docker compose logs web` shows errors with tracebacks. |
| Database connections | `suntrap/settings.py` | `CONN_MAX_AGE`, `CONN_HEALTH_CHECKS` | Reuses connections for 60 s instead of reconnecting on every request. |
| Check it | command | `python manage.py check --deploy` | Django's own production checklist. |
| What goes in the image | `.dockerignore` | | Keeps `.env` (secrets), `.git`, `data/raw`, `docs/` and other clutter out of the image. |
| The image | `Dockerfile` | | Only the GDAL/GEOS/PROJ run-time libraries, Python packages in their own cached layer, `collectstatic` at build time, runs as user `suntrap` (not root). Gunicorn by default. 736 MB, down from 1.49 GB. |
| Production stack | `docker-compose.prod.yml` | | `db` (no open port), `web` (Gunicorn, runs `migrate` on start), `caddy` (the only service on ports 80/443). No pgAdmin. `restart: unless-stopped`. Own network, 172.29.0.0/16. Settings from `.env.prod` (template: `.env.prod.example`). |
| HTTPS | `Caddyfile` | | Gets and renews a free Let's Encrypt certificate for `SITE_ADDRESS`, compresses responses, passes requests to `web:8000` with `X-Forwarded-Proto`. |
| Web server | `gunicorn.conf.py` | | 3 worker processes, 60 s timeout, workers recycled every ~1,000 requests, request log to the console. Development still uses `runserver` (`command:` in `docker-compose.yml`). |
| Live server | Azure portal | VM `suntrap-vm`, resource group `suntrap-rg` | Ubuntu 24.04, Spain Central, D2s_v4. https://suntrap-emma.spaincentral.cloudapp.azure.com. Only ports 22, 80, 443 open. Setup steps: README, "Cloud deployment (Azure)". |
| Log in to the server | PowerShell | `ssh -i $HOME\.ssh\suntrap_azure emma@suntrap-emma.spaincentral.cloudapp.azure.com` | The code is in `~/SunTrap`, cloned with a read-only GitHub deploy key. `.env.prod` (secrets) exists only on the server. |
| Update the live site | on the server | `git pull` then `docker compose -f docker-compose.prod.yml up -d --build` | Rebuilds the image with the new code. `web` runs `migrate` on start, so new migrations apply automatically. |
