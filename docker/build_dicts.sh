#!/bin/sh
# Build plain word lists (one word per line, UTF-8) from the Hunspell dictionaries, for the
# subtitle spelling and language checks. Usage: build_dicts.sh <output dir>
set -e
out="${1:-/usr/share/curatarr/dict}"
mkdir -p "$out"
expand() {
  dic="/usr/share/hunspell/$1.dic"; aff="/usr/share/hunspell/$1.aff"
  enc=$(grep -m1 '^SET ' "$aff" | awk '{print $2}' | tr -d '\r')
  unmunch "$dic" "$aff" 2>/dev/null | iconv -f "${enc:-UTF-8}" -t UTF-8 -c
}
expand sv_SE | tr '[:upper:]' '[:lower:]' | sort -u > "$out/sv.txt"
{ expand en_US; expand en_GB 2>/dev/null || true; } | tr '[:upper:]' '[:lower:]' | sort -u > "$out/en.txt"
wc -l "$out/sv.txt" "$out/en.txt"
