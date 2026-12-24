#!/bin/sh
set -e
# Entrypoint intentionally does NOT run migrations so multiple web workers never race on DDL.
exec "$@"
