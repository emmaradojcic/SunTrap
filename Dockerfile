# Sun Trap web app: Django + GeoDjango, served by Gunicorn.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# GeoDjango needs the GDAL, GEOS and PROJ libraries; gdal-bin brings in all three.
# Only the run-time libraries: nothing gets compiled, so no -dev packages.
RUN apt-get update \
    && apt-get install -y --no-install-recommends binutils gdal-bin \
    && rm -rf /var/lib/apt/lists/*

# Run as an ordinary user, not root. /app belongs to that user so it can write
# the collected static files there.
RUN useradd --create-home --uid 1000 suntrap \
    && mkdir /app && chown suntrap:suntrap /app
WORKDIR /app

# Python packages first, in their own layer: Docker reuses it from the cache
# and only reinstalls when requirements.txt changes.
COPY requirements.txt .
RUN pip install -r requirements.txt

# The app itself (.dockerignore keeps .env, .git and other clutter out)
COPY --chown=suntrap:suntrap . .
USER suntrap

# Gather the static files (CSS, JS, images) for WhiteNoise. settings.py needs these
# variables to load, but collectstatic never uses them, so placeholders are fine;
# the real values come from .env when the container runs.
RUN DJANGO_SECRET_KEY=only-for-collectstatic DJANGO_DEBUG=False \
    POSTGRES_DB=unused POSTGRES_USER=unused POSTGRES_PASSWORD=unused \
    python manage.py collectstatic --noinput

EXPOSE 8000

# Production server. (docker-compose.yml swaps this for runserver during development.)
CMD ["gunicorn", "suntrap.wsgi:application", "--config", "gunicorn.conf.py"]
