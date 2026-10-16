# Sun Trap: Step 1 setup

Goal for this step: Django, PostGIS and pgAdmin all running in Docker, with the Django admin working. No app features yet.

## 1. Repo

Accept the GitHub Classroom assignment, clone the repo, and copy these starter files into it.

```bash
cp .env.example .env      # then edit .env with your own passwords
```

## 2. Build and create the Django project

```bash
docker compose build
docker compose run --rm web django-admin startproject suntrap .
docker compose run --rm web python manage.py startapp shade
```

`suntrap` is the project (settings, urls). `shade` is the app where buildings, spots, strolls and the shadow logic will live.

## 3. Edit `suntrap/settings.py`

Add at the top:

```python
import os
```

Replace SECRET_KEY, DEBUG and ALLOWED_HOSTS with:

```python
SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
DEBUG = os.environ.get("DJANGO_DEBUG", "False") == "True"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost").split(",")
```

Add to INSTALLED_APPS:

```python
    "django.contrib.gis",
    "rest_framework",
    "rest_framework_gis",
    "shade",
```

Replace the DATABASES block with:

```python
DATABASES = {
    "default": {
        "ENGINE": "django.contrib.gis.db.backends.postgis",
        "NAME": os.environ["POSTGRES_DB"],
        "USER": os.environ["POSTGRES_USER"],
        "PASSWORD": os.environ["POSTGRES_PASSWORD"],
        "HOST": os.environ.get("POSTGRES_HOST", "db"),
        "PORT": os.environ.get("POSTGRES_PORT", "5432"),
    }
}
```

Set the time zone (this matters for sun calculations later):

```python
TIME_ZONE = "Europe/Dublin"
USE_TZ = True
```

## 4. Run it

```bash
docker compose up -d
docker compose exec web python manage.py migrate
docker compose exec web python manage.py createsuperuser
```

Check:
- http://localhost:8000/admin works and you can log in
- http://localhost:5050 opens pgAdmin. Add a server with host `db`, port `5432`, and the user/password from `.env`
- In pgAdmin, run `SELECT postgis_full_version();` to confirm PostGIS is on

## 5. Commit

```bash
git add .
git commit -m "Docker setup: Django, PostGIS, pgAdmin on custom network"
git push
```

Check that `.env` did NOT get committed (it's in .gitignore).

## Common problems

- Port 5432 already in use: you have Postgres installed locally. Change the db ports line to `"5433:5432"`.
- Web starts before the database is ready: the healthcheck should handle this. If not, run `docker compose restart web`.
- GDAL errors on startup: make sure you rebuilt after any Dockerfile change (`docker compose build --no-cache`).
