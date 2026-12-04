#!/bin/sh
# Screenshot a report with a headless Chromium, to look at it before handing it over.
#   shot.sh <file-or-url> <out.png> <width> <height> [dark]
# The browser is $CHROME, or the first of chromium, chromium-browser, google-chrome(-stable) on PATH.
CH="${CHROME:-$(command -v chromium || command -v chromium-browser || command -v google-chrome || command -v google-chrome-stable)}"
[ -x "$CH" ] || { echo "no Chromium found; set CHROME=/path/to/chromium" >&2; exit 1; }
case "$1" in file:*|http*) U="$1";; *) U="file://$(realpath "$1")";; esac
EXTRA=""
[ "$5" = "dark" ] && EXTRA="--blink-settings=preferredColorScheme=0"
timeout 180 "$CH" --headless=new --no-sandbox --disable-gpu --hide-scrollbars $EXTRA --window-size="$3,$4" --screenshot="$2" "$U" 2>&1 | grep -E 'written|rror:' | grep -v dbus
