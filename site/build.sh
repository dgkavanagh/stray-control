#!/bin/sh
# Assemble the site's brand CSS and fonts from the repo's single sources.
# Run from anywhere; needs `npm ci` in frontend/ for the font files.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(dirname "$here")
mkdir -p "$here/branding" "$here/fonts"
cp "$root/branding/tokens.css" "$root/branding/components.css" "$here/branding/"
for w in 400 500 600; do
  for f in sans mono; do
    cp "$root/frontend/node_modules/@fontsource/ibm-plex-$f/files/ibm-plex-$f-latin-$w-normal.woff2" "$here/fonts/"
  done
done
echo "site assets ready in $here"
