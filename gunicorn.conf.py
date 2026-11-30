"""
Gunicorn settings: the production web server that runs Django (instead of runserver).

Gunicorn starts several worker processes, so one slow request (a long sunniest
route, say) doesn't hold up everyone else.
"""
import os

# Listen on all addresses inside the container; Caddy forwards requests here.
bind = "0.0.0.0:8000"

# A common rule of thumb is 2 x CPU cores + 1. A small cloud VM has 1-2 cores.
workers = int(os.environ.get("GUNICORN_WORKERS", "3"))

# Give up on a request after 60 seconds (the slowest real requests take about 1 second).
timeout = 60

# Restart each worker after about 1,000 requests, so any slow memory growth can't build up.
max_requests = 1000
max_requests_jitter = 100

# Log every request and any errors to the console, so `docker compose logs web` shows them.
accesslog = "-"
errorlog = "-"
