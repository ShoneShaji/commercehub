#!/bin/sh
set -e
echo "[release] Running Django database migrations..."
python manage.py migrate --noinput
echo "[release] Collecting static assets..."
python manage.py collectstatic --noinput
echo "[release] Release step complete."
