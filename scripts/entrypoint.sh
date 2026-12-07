#!/bin/sh
set -eu

if [ -z "${SECRET_KEY:-}" ]; then
  echo "ERROR: SECRET_KEY environment variable is required." >&2
  exit 1
fi

if [ -z "${API_TOKEN:-}" ]; then
  echo "ERROR: API_TOKEN environment variable is required." >&2
  exit 1
fi

echo "Running database migrations..."
alembic -c migrations/alembic.ini upgrade head

if [ -n "${BOOTSTRAP_ADMIN_USERNAME:-}" ] && [ -n "${BOOTSTRAP_ADMIN_PASSWORD:-}" ]; then
  echo "Bootstrapping initial admin account if needed..."
  flask --app app.run bootstrap-admin
fi

PORT="${PORT:-8000}"
echo "Starting server on 0.0.0.0:${PORT}..."
exec waitress-serve --host=0.0.0.0 --port="${PORT}" app.run:app
