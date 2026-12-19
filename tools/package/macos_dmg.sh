#!/usr/bin/env bash
# Build, sign, notarise and verify a compressed macOS disk image (.dmg).
# Only status messages are public. Apple's diagnostics can include the signer.
set -euo pipefail
if [ $# -lt 2 ] || [ $# -gt 3 ]; then
  echo "usage: macos_dmg.sh APP DMG [VOLUME_NAME]" >&2
  exit 2
fi
app=$1
dmg=$2
volname=${3:-$(basename "$app" .app)}
stage="input validation"
exec 3>&2
exec >/dev/null 2>&1
trap 'echo "Mac DMG distribution failed during $stage" >&3' ERR
signer=${POLYGLOTIC_REAL_CODESIGN:-/usr/bin/codesign}
[ -d "$app" ]
[ -n "$dmg" ]
[ -n "$volname" ]
identity="${POLYGLOTIC_CODESIGN_IDENTITY:-}"
valid_identity=1
case "$identity" in
  ""|*[!0123456789ABCDEFabcdef]*) valid_identity=0 ;;
esac
[ "$valid_identity" -eq 1 ]
[ "${#identity}" -eq 40 ]
[ -n "${SIGNING_KEYCHAIN:-}" ]

stage="DMG staging"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/stage"
ditto "$app" "$work/stage/$(basename "$app")"
ln -s /Applications "$work/stage/Applications"

stage="DMG creation"
mkdir -p "$(dirname "$dmg")"
for attempt in 1 2 3; do
  if hdiutil create -volname "$volname" -srcfolder "$work/stage" -ov -format UDZO "$dmg"; then
    break
  fi
  [ "$attempt" -lt 3 ]
  sleep 2
done

stage="DMG signing"
"$signer" --force --timestamp --sign "$POLYGLOTIC_CODESIGN_IDENTITY" \
  --keychain "$SIGNING_KEYCHAIN" "$dmg"

stage="DMG signature verification"
"$signer" --verify --strict "$dmg"

stage="Apple notarisation"
xcrun notarytool submit "$dmg" --wait --output-format json \
  --keychain-profile polyglotic --keychain "$SIGNING_KEYCHAIN" |
  jq -e '.status == "Accepted"'

stage="DMG stapling"
xcrun stapler staple "$dmg"

stage="ticket validation"
xcrun stapler validate "$dmg"

stage="Gatekeeper assessment"
spctl -a -t open --context context:primary-signature -vvv "$dmg"

echo "Developer ID DMG signature, ticket and Gatekeeper checks passed" >&3
