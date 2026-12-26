release: python manage.py migrate --noinput
web: gunicorn config.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers 3 --threads 2 --timeout 60 --access-logfile - --error-logfile -
worker: celery -A config worker -l info --concurrency=2
beat: celery -A config beat -l info --schedule=/tmp/celerybeat-schedule
