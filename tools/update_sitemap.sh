#!/bin/sh
# Regenerate the public sitemap index and section maps, then publish the index
# at the site root for nginx to serve immediately.
set -eu

BASE_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$BASE_DIR"

dmojsite/bin/python manage.py generate_sitemap static \
    -d sitemaps \
    -P https://fptoj.com/static/sitemaps/

cp static/sitemap.xml "$BASE_DIR/sitemap.xml"
echo "Updated $BASE_DIR/sitemap.xml and $BASE_DIR/static/sitemaps/"
