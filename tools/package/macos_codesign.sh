#!/usr/bin/env bash
# `codesign` as Velopack's `vpk pack` calls it on a Mac, made to sign as
# tools/package/build.py's `sign` does. pack.sh puts it
# first on vpk's PATH, under the name `codesign`.
#
# vpk 1.2.161 signs what it adds to the app (UpdateMac) and then the bundle
# with timestamp, runtime and .NET entitlements. Give only the app our
# audio permission. Staple the final bundle before vpk makes either archive.
set -euo pipefail
real=${POLYGLOTIC_REAL_CODESIGN:-/usr/bin/codesign}
args=()
identity=""
target="${!#}"
while [ $# -gt 0 ]; do
  case "$1" in
    --timestamp) ;;
    --options | --entitlements) shift ;; # and its value
    -s | --sign) identity=$2; args+=("$1" "$2"); shift ;;
    *) args+=("$1") ;;
  esac
  shift
done
if [ -n "${POLYGLOTIC_DEVELOPER_ID:-}" ]; then
  [ -n "$identity" ] && [ "$identity" != - ] || exit 1
  [ "$identity" = "${POLYGLOTIC_CODESIGN_IDENTITY:-}" ] || exit 1
  here=$(cd "$(dirname "$0")" && pwd)
  args=(--timestamp --options runtime "${args[@]}")
  case "$target" in
    *.app|*.app/) args=(--entitlements "$here/macos.entitlements" "${args[@]}") ;;
  esac
  "$real" "${args[@]}" >/dev/null 2>&1 || { echo "Developer ID signing failed" >&2; exit 1; }
  case "$target" in
    *.app|*.app/)
      if [ "${POLYGLOTIC_NOTARIZE:-}" = 1 ]; then
        bash "$here/macos_notary.sh" submit "$target"
      fi ;;
  esac
  exit 0
elif [ -n "$identity" ] && [ "$identity" != - ]; then
  args=(--timestamp=none "${args[@]}")
fi
exec "$real" "${args[@]}"
