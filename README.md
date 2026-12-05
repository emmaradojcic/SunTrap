# Sun Trap

**Find the sunny spots in Dublin city centre, at any time of day.**

Sun Trap is a location-based web app that works out which beer gardens, café terraces, parks and benches are in the sun. It projects a shadow from every building in the city centre for any date and time, then checks which outdoor spots those shadows cover. You can scrub through the day and watch the shadows move, find the nearest sunshine to where you are, and plan a walk that sticks to the sunny side of the street. It checks the cloud forecast too, tells you when each spot will be sunny today, and can remind you before it is. It installs on a phone as an app.

Built for the Advanced Web Mapping module, TU Dublin: CA1 (the map, shadows, routing and accounts) and CA2 (the installable app, location, weather, sun times and reminders, the cloud deployment, and a cleaned-up API and ORM).

**Live site:** https://suntrap-emma.spaincentral.cloudapp.azure.com (API documentation at [`/api/docs/`](https://suntrap-emma.spaincentral.cloudapp.azure.com/api/docs/))

![Sun Trap installed as an app: the blue dot from Sun near me at Trinity College, sunny spots in yellow, shaded spots in grey, building shadows in indigo, the weather line and a sun reminder in the panel](docs/screenshots/app-sun-near-me.png)

---

## Contents

1. [Features](#features)
2. [Technology stack](#technology-stack)
3. [Setup (local Docker deployment)](#setup-local-docker-deployment)
4. [Cloud deployment (Azure)](#cloud-deployment-azure)
5. [Test credentials](#test-credentials)
6. [User guide](#user-guide)
7. [Architecture](#architecture)
8. [How the shadows are calculated](#how-the-shadows-are-calculated)
9. [Spatial queries](#spatial-queries)
10. [Database schema](#database-schema)
11. [API documentation](#api-documentation)
12. [Security](#security)
13. [Known issues and limitations](#known-issues-and-limitations)
14. [Screenshots](#screenshots)
15. [Data sources and credits](#data-sources-and-credits)

---

## Features

### The map (CA1)

- **Live shadow map.** Every building in the area casts a shadow for the chosen date and time, calculated in PostGIS from the sun's real position.
- **Daylight time slider.** The slider's track is painted with that day's night, dawn, noon and dusk. Drag it, or press **Play the day** to sweep the shadows across the city from sunrise to sunset.
- **Sun or shade for every spot.** About 400 beer gardens, café terraces, parks and benches are shown yellow (in the sun) or grey (in the shade), and the panel counts how many are sunny.
- **Nearest sunshine.** Tap anywhere and the app lists the five closest spots that are in the sun right now, with walking distances.
- **Sunny Stroll walking directions.** Click a start, any stops and a destination. pgRouting finds two routes along real streets: the **quickest** and the **sunniest**. The route is coloured yellow where it's sunny and indigo where it's shaded, with a percentage. Because shadows move, the sunniest route changes through the day.
- **Accounts.** Sign up, log in and log out from the map.
- **Add, edit, move and delete spots** from the map. You can only change spots you added, and admins can change any spot.
- **Save strolls** to your account, reopen them later at any time of day, and delete them.
- **Interactive API documentation** (Swagger) at `/api/docs/`.
- **Responsive.** On a phone the map sits on top with the controls underneath (or a slim sidebar when the phone is on its side). Keyboard focus is visible and reduced-motion settings are respected.

### Added in CA2

- **Installable app (PWA).** A web app manifest, app icons and a service worker. Chrome, Edge and Android show an **Install app** link; iPhones get the Add to Home Screen steps. Without a connection it shows a friendly offline page.
- **Sun near me.** Uses the phone's location to drop the pin where you're standing, sets the time to now, and lists the nearest sunny spots.
- **Walking area.** "Where can I get to in 5, 10 or 15 minutes?" pgRouting finds every street you can reach and PostGIS turns them into an area, with a count of the sunny spots inside.
- **Weather-aware sunshine.** The hourly cloud forecast from Open-Meteo: a line such as "Overcast (100% cloud), so little direct sun this hour", a strip of hourly cloud under the time slider, and "if the clouds part" on the spot count.
- **Sun times for every spot.** A spot's popup lists when it's in direct sun that day, e.g. "10:10–14:00, Mostly cloudy", worked out from the shadows every 10 minutes and joined with the forecast.
- **Sun reminders.** **Remind me when it's sunny** on any spot. Sun Trap notifies you 15 minutes before each sunny window, skipping windows the forecast says will get no sunshine.
- **Cloud deployment.** Live on Azure with HTTPS (Caddy and Let's Encrypt), Gunicorn and PostGIS in Docker.
- **A consistent, documented API.** The same rules for every endpoint, every input validated, JSON errors, response shapes in Swagger that are checked by the tests, and the spatial queries rewritten with the GeoDjango ORM.

## Technology stack

| Layer | Technology |
|---|---|
| Database | PostgreSQL 16, PostGIS 3.5, pgRouting 3.8 (Docker image `pgrouting/pgrouting:16-3.5-3.8`) |
| Back end | Python 3.12, Django 6.1 with GeoDjango, Django REST Framework, djangorestframework-gis, drf-spectacular (OpenAPI/Swagger) |
| Sun position | `astral` (solar elevation and azimuth for Dublin) |
| Front end | Leaflet 1.9.4, Bootstrap 5.3.3, plain JavaScript (`fetch`, `async`/`await`), OpenStreetMap tiles |
| Installable app | Progressive Web App: web app manifest, service worker (offline page, cached files, notifications), Geolocation and Notifications APIs |
| Data | OpenStreetMap via the Overpass API (buildings, outdoor spots, walking network); weather forecast from Open-Meteo |
| Deployment | Development: Docker Compose with `web` (Django `runserver`), `db` (PostGIS + pgRouting), `pgadmin`, on a custom bridge network `172.28.0.0/16`. Production: Azure Ubuntu VM running `docker-compose.prod.yml` with Caddy (automatic HTTPS), Gunicorn and PostGIS |
| Admin tools | Django admin (with map widgets), pgAdmin 4 |

## Setup (local Docker deployment)

This runs the whole app on your own machine for development. For the live version on Azure, see [Cloud deployment (Azure)](#cloud-deployment-azure).

**You need:** Docker Desktop (with WSL 2 on Windows) and Git.

```bash
# 1. Get the code
git clone https://github.com/emmaradojcic/SunTrap.git
cd SunTrap

# 2. Create your environment file and fill in your own values
cp .env.example .env            # Windows PowerShell: copy .env.example .env

# 3. Build and start the three containers
docker compose up -d --build

# 4. Create the database tables (this also switches on pgRouting)
docker compose exec web python manage.py migrate

# 5. Import buildings, outdoor spots and the walking network from OpenStreetMap
docker compose exec web python manage.py import_osm

# 6. Create an admin account
docker compose exec web python manage.py createsuperuser
```

Then open:

| What | Address |
|---|---|
| The map | http://localhost:8000 |
| API documentation (Swagger) | http://localhost:8000/api/docs/ |
| Browsable API | http://localhost:8000/api/ |
| Django admin | http://localhost:8000/admin/ |
| pgAdmin | http://localhost:5050 (server host `db`, port `5432`) |

**About the import.** `import_osm` downloads from OpenStreetMap's public Overpass servers. They are often busy; if one fails, the command automatically tries two mirror servers. Downloads are cached in `data/raw/`, so later runs (and the demo) work offline. Use `--refresh` to download fresh data, or `--clear` to remove previously imported data first.

**Stopping.** `docker compose down` stops everything and keeps the data. Don't add `-v`, because that deletes the database volume.

### Environment variables

All configuration comes from `.env`. See [`.env.example`](.env.example). No secrets are committed.

| Variable | Purpose |
|---|---|
| `DJANGO_SECRET_KEY` | Django's signing key (50+ random characters) |
| `DJANGO_DEBUG` | `True` for local development |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated host names |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT` | Database connection (host is the Docker service name `db`) |
| `PGADMIN_EMAIL`, `PGADMIN_PASSWORD` | pgAdmin login |

### Running the tests

```bash
docker compose exec web python manage.py test shade
```

100 automated tests in `shade/tests.py` cover the sun position, shadow direction, which spots are in the sun, stroll sunshine, quickest vs sunniest routing, permissions, validation and security (CSRF, login rate limiting, password rules), plus input checking for every endpoint, JSON error responses, the documented response shapes, nearest sunny spots, courtyards, the walking area, routing around unconnected paths and the installable-app manifest, service worker and offline page, the weather forecast, each spot's sun times and sun reminders (with Open-Meteo faked, so the tests never need the internet). Django runs them against a temporary test database, so your real data isn't affected.

## Cloud deployment (Azure)

The live site runs at **https://suntrap-emma.spaincentral.cloudapp.azure.com**.

### How it's set up

```
Internet ──HTTPS──▶ Caddy (ports 80/443) ──▶ Gunicorn + Django (web:8000) ──▶ PostGIS + pgRouting (db:5432)
                    └──────────── Docker Compose on an Azure Ubuntu 24.04 VM ────────────┘
```

| Part | Choice | Why |
|---|---|---|
| Cloud | Microsoft Azure, Azure for Students subscription | Free credit through TU Dublin |
| Server | Ubuntu Server 24.04 LTS VM, size Standard_D2s_v4 (2 vCPUs, 8 GB RAM), region Spain Central | Student subscriptions only allow a few regions, and the cheaper B-series sizes weren't available in any of them |
| Address | Azure DNS name label `suntrap-emma` | Gives a stable host name, which Let's Encrypt needs for a certificate |
| Firewall | Azure network security group: only ports 22 (SSH), 80 and 443 open | The database and Gunicorn aren't reachable from outside |
| Containers | [`docker-compose.prod.yml`](docker-compose.prod.yml): `db`, `web`, `caddy` | The same images as development, but with production settings |
| HTTPS | [`Caddyfile`](Caddyfile) | Caddy gets and renews a free Let's Encrypt certificate by itself and redirects http:// to https:// |
| Settings | `.env.prod` on the server only (template: [`.env.prod.example`](.env.prod.example)) | `DEBUG=False`, random secret key and database password, HSTS on |
| Code | `git clone` over SSH with a read-only GitHub deploy key | The server can read this one repository and nothing else |

### Setting it up from scratch

1. **Create the VM** in the Azure portal: Ubuntu Server 24.04 LTS, SSH public key login, inbound ports 22, 80 and 443. On the VM's Overview page, set a **DNS name label**.
2. **Log in and install Docker:**
   ```bash
   ssh -i ~/.ssh/suntrap_azure emma@suntrap-emma.spaincentral.cloudapp.azure.com
   sudo apt update && sudo apt upgrade -y
   curl -fsSL https://get.docker.com | sudo sh
   sudo usermod -aG docker $USER      # then log out and back in
   ```
3. **Get the code.** Make a key on the server (`ssh-keygen -t ed25519 -f ~/.ssh/github_deploy`), add the `.pub` file as a read-only **deploy key** in the GitHub repository settings, then:
   ```bash
   git clone git@github.com:emmaradojcic/SunTrap.git ~/SunTrap
   cd ~/SunTrap
   ```
4. **Copy the OpenStreetMap cache** (optional, so the server uses exactly the same data). From the laptop:
   ```bash
   scp data/raw/*.json emma@<server>:~/SunTrap/data/raw/
   ```
   On the server, `sudo chown -R 1000:1000 data`, because the app runs as user 1000 inside the container.
5. **Create `.env.prod`** from `.env.prod.example`. Set the site address in `SITE_ADDRESS`, `DJANGO_ALLOWED_HOSTS` and `DJANGO_CSRF_TRUSTED_ORIGINS`, and generate the secrets with `openssl rand -hex 32`. Then `chmod 600 .env.prod`.
6. **Start everything, then load the data and make an admin account:**
   ```bash
   docker compose -f docker-compose.prod.yml up -d --build
   docker compose -f docker-compose.prod.yml exec web python manage.py import_osm
   docker compose -f docker-compose.prod.yml exec web python manage.py createsuperuser
   ```
   Migrations run automatically every time the `web` container starts.

### Updating the live site

After pushing new commits to GitHub:

```bash
cd ~/SunTrap
git pull
docker compose -f docker-compose.prod.yml up -d --build
```

Useful checks: `docker compose -f docker-compose.prod.yml ps` (are all three running?) and `docker compose -f docker-compose.prod.yml logs web` (errors with tracebacks).

## Test credentials

For assessment, an ordinary (non-admin) account is set up in the demo database:

| Username | Password |
|---|---|
| `demo` | `sunny-dublin-demo` |

You can also create your own account from the map with **Log in → Create an account**.

## User guide

1. **Pick a time.** Drag the slider, or use **Now** for the current time and **Midsummer** for a long sunny afternoon. **Play the day** animates from sunrise to sunset.
2. **Read the map.** Indigo areas are building shadows. Yellow dots are in the sun and grey dots are in the shade. Click a dot for its name and details. Use the chips (Beer gardens, Café terraces, Parks, Benches) to show or hide each type.
3. **Find the nearest sunshine.** Click anywhere on the map. A pin drops, and the panel lists the five closest sunny spots with distances. Click a name to fly to it.
4. **Plan a sunny stroll.** Click **Plan a stroll**, click where you'll start, then where you're going (add stops if you like), and press **Finish**. Choose **Sunniest** or **Quickest** to compare. Move the time slider to see how the routes change. Log in to **Save stroll**, and reopen it later from **Your strolls**.
5. **Add a spot.** Log in, click **Add a spot**, click its location on the map, and fill in the form. To change one of your spots later, click it and choose **Edit** (where **Move it** changes its location) or **Delete**.
6. **See how far you can walk.** After dropping a pin, choose a **Walking area** of 5, 10 or 15 minutes. The dashed area is everywhere you can reach on foot, with a count of its sunny spots.
7. **Check the clouds.** Under the slider, the strip shows the day's cloud hour by hour (yellow is clear, grey is cloudy), and the line under the sun says what the sky will be like at the chosen time.
8. **See a spot's sun times.** Click any spot: its popup lists when it's in direct sun on the chosen day, with the forecast for each window.
9. **Get a reminder.** Logged in, click **Remind me when it's sunny** in a spot's popup and allow notifications. Your spots appear under **Sun reminders** with their next sunny time, and Sun Trap notifies you 15 minutes before, while it's open.
10. **Use it on your phone.** Open the live site and tap **Install app** (on iPhone: Share, then Add to Home Screen). Tap **Sun near me** to find the nearest sunshine to where you're standing.

## Architecture

```mermaid
flowchart LR
    subgraph Browser
        UI["Map page<br/>Leaflet + Bootstrap<br/>JS modules"]
    end

    subgraph Docker["Docker network suntrap_net · 172.28.0.0/16"]
        WEB["web · 172.28.0.12 · port 8000<br/>Django + Django REST Framework<br/>views → services.py"]
        DB[("db · 172.28.0.10 · port 5432<br/>PostgreSQL 16<br/>PostGIS + pgRouting")]
        PGA["pgadmin · 172.28.0.11 · port 5050"]
    end

    TILES["OpenStreetMap<br/>tile server"]
    OVERPASS["Overpass API<br/>(OpenStreetMap data)"]
    METEO["Open-Meteo<br/>(weather forecast)"]

    UI -- "fetch(): JSON / GeoJSON<br/>session cookie + CSRF token" --> WEB
    WEB -- "ORM + spatial SQL" --> DB
    PGA -- "SQL" --> DB
    UI -- "map tiles" --> TILES
    WEB -. "import_osm (one-off, cached)" .-> OVERPASS
    WEB -- "hourly cloud forecast (cached 30 min)" --> METEO
```

The app follows Django's model-view-template pattern, with the business logic separated out:

| Part | File | Role |
|---|---|---|
| Models | `shade/models.py` | `Building`, `Spot`, `Stroll`, `Walkway`, `SunAlert` |
| Weather | `shade/weather.py` | Gets Dublin's hourly cloud and sunshine forecast from Open-Meteo and caches it |
| Spatial logic | `shade/services.py` | Sun position, shadows, sun/shade checks, nearest sunshine, walking area, sun times, stroll sunshine, routing. Kept out of the views, so the views stay thin and the tests can call these functions directly. |
| API views | `shade/views.py`, `shade/auth_views.py` | Parse and validate requests, call `services.py`, return GeoJSON |
| Validation | `shade/serializers.py` | Field and geometry rules (e.g. spots must be in County Dublin) |
| Permissions | `shade/permissions.py` | Owners (and admins) only can change things |
| Template | `shade/templates/shade/map.html` | A single page. All data is loaded from the API, so the front end is decoupled. |
| Front end | `shade/static/shade/js/` (one ES module per feature, `main.js` is the entry), `css/map.css` | Map, time controls, forms, routing |
| Installable app | `shade/templates/shade/manifest.webmanifest`, `sw.js`, `offline.html`; `shade/static/shade/icons/` | Manifest, service worker (served at `/sw.js` so it covers the whole site) and offline page |
| Data import | `shade/management/commands/import_osm.py` | Downloads and cleans OpenStreetMap data |

**What happens when you drag the time slider:** `refresh.js` waits 150ms after the last movement, cancels any older requests that are still loading, and requests `/api/shadows/` and `/api/spots/sunny/` for the visible map area and the new time. `services.py` works out the sun's position with `astral` and runs one SQL query per endpoint in PostGIS. The browser redraws the shadows and recolours the spots.

## How the shadows are calculated

1. **Sun position.** `astral` gives the sun's **elevation** (height above the horizon) and **azimuth** (compass direction) for the chosen time, seen from the centre of Dublin.
2. **Shadow length.** A building of height *h* casts a shadow *h / tan(elevation)* long, pointing directly away from the sun. Very low sun is capped at 400m.
3. **Shadow shape.** In PostGIS, each footprint is converted to Irish Transverse Mercator (**EPSG:2157**) so that distances are in metres. A copy is shifted along the shadow direction (`ST_Translate`), and the original and shifted shapes are wrapped together (`ST_ConvexHull`). That hull is the shadow.
4. **Building heights.** OpenStreetMap's `height` tag is used where present. Otherwise the height is the number of floors × 3m, and otherwise a 12m default (about four storeys). Each building records which method was used (`height_source`).
5. **Night.** Below 1° of elevation everything is in shade, and the map dims.

Geometries are stored in WGS84 (EPSG:4326) because that's what Leaflet and GeoJSON use, and they are only transformed to EPSG:2157 for measurements.

## Spatial queries

All of these are in `shade/services.py` unless noted, written with the GeoDjango ORM (custom functions for `ST_MakeLine`, `ST_ConvexHull` and `ST_CollectionExtract` are in `shade/geofuncs.py`). The only raw SQL is pgRouting's functions, which Django has no equivalent for. They use the GiST spatial indexes wherever possible.

| # | Feature | Technique |
|---|---|---|
| 1 | Shadow projection | `ST_Transform` to EPSG:2157, `ST_Translate`, `ST_Collect`, `ST_ConvexHull` |
| 2 | Only work on the visible area | `&&` bounding-box test against `ST_MakeEnvelope`, which uses the GiST index |
| 3 | Is a spot in the sun? | An `Exists()` subquery: is there a building whose footprint crosses the line from the spot towards the sun (`ST_MakeLine` + `ST_Translate`, `ST_Intersects`, index-assisted) and whose shadow covers the spot? The spot's own building is ignored (`ST_Contains`), because OSM often places a pub as a point inside its building |
| 4 | Nearest sunny spots | `ST_DWithin` radius search and `ST_Distance` ranking, in metres |
| 5 | How sunny is a route? | `ST_Union` of the shadows touching the route, `ST_Intersection` with the route, `ST_CollectionExtract` and `ST_Length` |
| 6 | Snap a click to the street network | K-nearest-neighbour ordering with `<->` (index-assisted), then geography `ST_Distance` |
| 7 | Quickest and sunniest walking routes | **pgRouting** `pgr_dijkstra`. For the sunniest route each street's cost is its length plus 2× the metres of it in shadow at that moment. |
| 8 | Building the walking network | OSM ways are cut into junction-to-junction edges (`import_osm.py`), and lengths are computed with `ST_Length(ST_Transform(…, 2157))` |
| 9 | Walking area | **pgRouting** `pgr_drivingDistance` finds the streets reachable in the time, then `ST_Buffer` and `ST_Union` turn them into one area; spots inside it are checked for sun |
| 10 | Leaving out unconnected paths | **pgRouting** `pgr_connectedComponents` marks stretches that aren't joined to the main network (`Walkway.in_main_network`) |
| 11 | A spot's sun times | Query 3 for one spot every 10 minutes from sunrise to sunset; sunny checks in a row become windows |
| 12 | Spot filtering and validation | `location__intersects` bounding-box filter (`views.py`), and a County Dublin containment check (`serializers.py`) |

**Performance.** All 3,287 shadows are calculated in under half a second in pgAdmin, and repeat API calls take about 0.1 seconds. Measures that keep it fast:

- **GiST indexes** on every geometry column, created automatically by GeoDjango.
- **Visible area only:** requests are limited to the area on screen (and the API rejects areas larger than 0.1°).
- **Only buildings that can matter:** a building is only checked against a spot if its footprint crosses the spot's line towards the sun, which the spatial index answers straight away, and `Exists()` stops at the first shadow found.
- **Caching:** the weather forecast is kept for 30 minutes and each spot's sun times for a day, so repeat requests skip the work.
- **Indexed temporary table for routing:** the sunniest route first writes that moment's shadows into a temporary table with its own GiST index, so pgRouting can cost every street against them quickly.

## Database schema

Migrations are in [`shade/migrations/`](shade/migrations/).

```mermaid
erDiagram
    auth_user ||--o{ shade_spot : "adds"
    auth_user ||--o{ shade_stroll : "saves"
    auth_user ||--o{ shade_sunalert : "watches"
    shade_spot ||--o{ shade_sunalert : "is watched in"

    shade_building {
        bigint id PK
        bigint osm_id "unique, from OpenStreetMap"
        varchar name
        polygon footprint "SRID 4326, GiST index"
        float height_m "metres"
        varchar height_source "tag, levels or default"
    }
    shade_spot {
        bigint id PK
        varchar name
        text description
        varchar category "beer_garden, terrace, bench, park"
        point location "SRID 4326, GiST index"
        bigint osm_id "unique, null if added by a user"
        int created_by_id FK "null for imported spots"
        timestamptz created_at
        timestamptz updated_at
    }
    shade_stroll {
        bigint id PK
        varchar name
        linestring path "SRID 4326, GiST index"
        varchar source "drawn, or gps (reserved for recorded walks)"
        int created_by_id FK
        timestamptz created_at
    }
    shade_sunalert {
        bigint id PK
        int user_id FK
        bigint spot_id FK "unique together with user_id"
        timestamptz created_at
    }
    shade_walkway {
        bigint id PK
        bigint osm_id "the OSM way it was cut from"
        varchar name
        varchar highway "OSM highway type"
        linestring geom "SRID 4326, GiST index"
        bigint source "junction (OSM node id), indexed"
        bigint target "junction (OSM node id), indexed"
        float length_m "metres"
        boolean in_main_network "false for unconnected bits, e.g. indoor corridors"
    }
    auth_user {
        int id PK
        varchar username
    }
```

**Design notes**

- **All three geometry types are used:** points (spots), lines (strolls and the walking network) and polygons (buildings).
- **Shadows aren't stored.** They depend on the time, so they're calculated on demand from the buildings. This avoids storing millions of time-specific rows.
- **`shade_walkway` is in pgRouting's standard edge format** (`id`, `source`, `target`, cost), so no separate topology step is needed.
- **Sun reminders** (`shade_sunalert`) link a user to a spot, one per pair (a unique constraint), and are deleted with either.
- **`Stroll.source`** is ready for walks recorded with GPS; only drawn strolls are made so far.
- **Data volume:** 3,287 buildings, 411 outdoor spots (45 beer gardens, 89 café terraces, 15 parks, 262 benches) and 7,324 walkway stretches.

## API documentation

Full interactive documentation, with request and response formats, is at **`/api/docs/`** (Swagger UI, generated by drf-spectacular). The OpenAPI schema is at `/api/schema/`.

Most endpoints take `?at=2027-06-21T15:00` (Dublin time, defaults to now) and `?bbox=west,south,east,north`. Map data is returned as GeoJSON.

| Method | Endpoint | Who | What it does |
|---|---|---|---|
| GET | `/api/sun/` | Anyone | Sun elevation and azimuth, sunrise, noon and sunset |
| GET | `/api/weather/` | Anyone | The day's cloud cover and sunshine forecast, hour by hour (from Open-Meteo) |
| GET | `/api/shadows/` | Anyone | Building shadows as a GeoJSON FeatureCollection |
| GET | `/api/spots/` | Anyone | List spots (filter by `category`, `bbox`) |
| POST | `/api/spots/` | Logged in | Add a spot (GeoJSON Feature) |
| GET | `/api/spots/{id}/` | Anyone | One spot |
| PATCH / PUT | `/api/spots/{id}/` | Owner or admin | Edit or move a spot |
| DELETE | `/api/spots/{id}/` | Owner or admin | Delete a spot |
| GET | `/api/spots/sunny/` | Anyone | Every spot in view with `in_sun`, plus a summary count |
| GET | `/api/spots/nearest-sunny/` | Anyone | Closest sunny spots to `lat`, `lon` (`radius`, `limit`) |
| GET | `/api/spots/within-walk/` | Anyone | The area you can walk to from `lat`, `lon` in `minutes` (1-15), and the spots in it, sunny or not |
| GET | `/api/spots/{id}/sun-times/` | Anyone | When a spot is in direct sun on a day (`?date=`), with the cloud forecast for each sunny window |
| POST | `/api/routes/` | Anyone | Walking directions. Body: `{"waypoints": <GeoJSON MultiPoint, 2-10 points>, "mode": "quickest" or "sunniest"}` |
| POST | `/api/strolls/check/` | Anyone | How much of a given LineString is sunny |
| GET / POST | `/api/strolls/` | Logged in | Your saved strolls, or save one |
| GET / PATCH / DELETE | `/api/strolls/{id}/` | Owner | One of your strolls |
| GET | `/api/strolls/{id}/sunshine/` | Owner | How sunny a saved stroll is at a given time |
| GET / POST | `/api/alerts/` | Logged in | Your sun reminders / watch a spot (`{"spot": 12}`) |
| DELETE | `/api/alerts/{id}/` | Owner | Stop a reminder |
| GET | `/api/alerts/upcoming/` | Logged in | The sunny windows on a day (`?date=`) for every spot you're watching |
| GET | `/api/auth/me/` | Anyone | Who is logged in (also sets the CSRF cookie) |
| POST | `/api/auth/login/`, `/api/auth/logout/`, `/api/auth/register/` | Anyone | Accounts |

Example:

```
GET /api/spots/nearest-sunny/?lat=53.3438&lon=-6.2546&at=2027-06-21T15:00
```

Errors come back as HTTP 400 with a plain-English message, for example `{"at": "Use ISO format, for example 2027-06-21T15:00."}`.

## Security

- **Secrets in `.env`.** All secrets are loaded from `.env` (and `.env.prod` on the server), which are git-ignored. Only `.env.example`, with placeholder values, is committed.
- **HTTPS in production.** Caddy serves the live site over HTTPS only, with HSTS, and the login and CSRF cookies are marked secure.
- **Permissions on every endpoint.** Reading is open. Creating needs a login. Editing and deleting are limited to the owner or an admin (`IsOwnerOrReadOnly`). Strolls and sun reminders are private to their owner. The map hides buttons you can't use, but the API is what enforces the rules.
- **CSRF protection.** Every request that changes data must carry Django's CSRF token; without it the API returns 403.
- **Rate limiting.** Login and sign-up allow 10 attempts per minute per IP address, to slow down password guessing.
- **Password rules.** Django's password validators require at least 8 characters, a password that isn't common and isn't all numbers, and one that isn't too similar to the username.
- **Input validation.** Coordinates must be in County Dublin (this also catches swapped latitude and longitude). Strolls must be 20m–10km long, map areas are size-limited, and dates must be valid.
- **SQL injection.** Raw SQL always uses query parameters. The one exception is the text pgRouting needs, which only contains numbers the server calculated itself.
- **No HTML injection.** User-entered names are escaped before being shown in popups.

## Known issues and limitations

- **Building heights are mostly estimates.** Only 19 buildings have a height tag in OpenStreetMap and 1,104 have a floor count. The other 2,164 (66%) use a 12m default, so their shadows are approximate.
- **Shadow shapes are simplified.** The convex hull slightly overestimates shadows for L-shaped and U-shaped buildings, so drawn shadows fill courtyards. The spot sun/shade check mostly avoids this: it only counts buildings whose real footprint lies between the spot and the sun.
- **Only buildings cast shadows.** Trees and terrain are ignored. Clouds come from one forecast for the whole city centre, so they don't vary street by street.
- **Forecast range.** Open-Meteo covers about three months back to two weeks ahead. Other dates show the shadows for a clear sky, and say so.
- **Sun times are checked every 10 minutes,** so a window's start and end are accurate to about 10 minutes.
- **Reminders need Sun Trap open** (in a tab or as the installed app), and assume the phone is on Irish time. Waking a closed app would need Web Push and a scheduler on the server.
- **Firefox can't install the app** (it doesn't support the install prompt); everything else works there.
- **The coverage area is fixed.** It runs roughly from Temple Bar and O'Connell Bridge to St Stephen's Green and Merrion Square. Shadows stop at the edge of this area.
- **Spots inside buildings.** OSM often places a pub as a point inside its own building. That building's shadow is ignored for that spot, which is usually right for beer gardens and terraces but not always.
- **Sunniest route is a trade-off.** It uses a fixed shade penalty (each shaded metre counts as 3 metres). It's good at short sunny detours, but it isn't a guarantee of the absolute sunniest path.
- **Overpass is unreliable.** The OpenStreetMap download servers are often overloaded. Mitigations: mirror fallback and a local cache.
- **Single server.** The live site is one Azure VM with the database on the same machine. That's plenty for this project, but there's no failover, and database backups would be the next thing to add.
- **Map tiles.** They come from OpenStreetMap's volunteer-run tile server, which is fine for light use like this but not for a public launch.
- **Login rate limit storage.** The rate limit uses Django's in-memory cache, so it resets when the server restarts.

## Screenshots

### New in CA2

**Installed as an app, with Sun near me.** The blue dot is the phone's location, the circle how accurate it is. The panel shows the weather line, the hourly cloud strip under the slider, and a sun reminder.

![Installed app with Sun near me](docs/screenshots/app-sun-near-me.png)

**On the iPhone home screen.**

![Sun Trap icon on an iPhone home screen](docs/screenshots/phone-home-screen.png)

**A spot's sun times for the day, with the forecast and the reminder button.**

![Spot popup with sun times](docs/screenshots/spot-sun-times.png)

**Weather: the sky this hour and the day's cloud under the time slider.**

![Weather line and cloud strip](docs/screenshots/weather-cloud-strip.png)

**Walking area: everywhere within 5 minutes on foot, and how many spots in it are sunny.**

![Five-minute walking area around St Stephen's Green](docs/screenshots/walking-area.png)

**Sun reminders.**

![Sun reminders list](docs/screenshots/sun-reminders.png)

**Offline page from the service worker.**

![You're offline page](docs/screenshots/offline-page.png)

**New API endpoints in Swagger: weather, sun times and reminders.**

![Weather endpoint](docs/screenshots/api-weather.png)
![Sun times endpoint](docs/screenshots/api-sun-times.png)
![Reminder endpoints](docs/screenshots/api-alerts.png)

### From CA1

**The map on a mid-October afternoon.** Long shadows cover most of the city; the parks and the Liffey quays stay sunny.

![Map overview](docs/screenshots/map-overview.png)

**Midsummer afternoon.**

![Map at midsummer](docs/screenshots/map-midsummer.png)

**Sunny Stroll: sunniest vs quickest route.**

![Sunniest and quickest walking routes](docs/screenshots/route-sunniest-vs-quickest.png)

**Nearest sunshine to a dropped pin.**

![Nearest sunny spots](docs/screenshots/nearest-sunshine.png)

**Adding a spot, and a spot's popup with Edit and Delete for its owner.**

![Add a spot form](docs/screenshots/spot-add-dialog.png)
![Spot popup](docs/screenshots/spot-popup-edit.png)

**Sign-up with Django's password rules.**

![Sign-up validation](docs/screenshots/signup-validation.png)

**Phone layout.**

![Phone layout](docs/screenshots/phone-layout.png)

**Swagger API documentation.**

![Swagger](docs/screenshots/api-swagger.png)

**API: spots marked in sun or shade, with a summary.**

![Sunny spots API](docs/screenshots/api-sunny-spots.png)

**API: nearest sunny spots, with distances in metres.**

![Nearest sunny API](docs/screenshots/api-nearest-sunny.png)

**Imported OpenStreetMap buildings in pgAdmin's geometry viewer.**

![pgAdmin](docs/screenshots/pgadmin-buildings.png)

**The three running containers.**

![docker compose ps](docs/screenshots/docker-containers.png)

**Django admin with map widgets.**

![Django admin](docs/screenshots/django-admin.png)

## Data sources and credits

- Map data © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors, available under the Open Database Licence (ODbL).
- Map tiles from the OpenStreetMap Foundation tile servers.
- Weather data by [Open-Meteo.com](https://open-meteo.com/), under CC BY 4.0.
- Sun position calculations: [astral](https://github.com/sffjunkie/astral).
- Routing: [pgRouting](https://pgrouting.org/).
- Generative AI (Claude, by Anthropic) was used as a coding assistant for design discussion, code generation and debugging. I ran, tested and integrated everything in this repository.

---

Emma Radojcic · c22369396 · BSc Computer Science International (TU858) · Technological University Dublin
