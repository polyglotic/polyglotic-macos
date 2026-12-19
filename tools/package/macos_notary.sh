#!/usr/bin/env bash
# Only status messages are public. Apple's diagnostics can include the signer.
set -euo pipefail
action=$1
app=$2
stage="signature verification"
exec 3>&2
exec >/dev/null 2>&1
trap 'echo "Mac distribution failed during $stage" >&3' ERR
signer=${POLYGLOTIC_REAL_CODESIGN:-/usr/bin/codesign}
identity="${POLYGLOTIC_CODESIGN_IDENTITY:-}"
valid_identity=1
case "$identity" in
  ""|*[!0123456789ABCDEFabcdef]*) valid_identity=0 ;;
esac
[ "$valid_identity" -eq 1 ]
[ "${#identity}" -eq 40 ]
"$signer" --verify --deep --strict "$app"
"$signer" --verify -R="anchor apple generic and certificate leaf = H\"$POLYGLOTIC_CODESIGN_IDENTITY\"" "$app"
signature=$("$signer" --display --verbose=4 "$app" 2>&1)
grep -q '^Authority=Developer ID Application: ' <<< "$signature"
grep -q '^Timestamp=' <<< "$signature"
grep -q '^CodeDirectory .*flags=.*runtime' <<< "$signature"

case "$action" in
  signed) exit 0 ;;
  submit)
    stage="notarisation archive"
    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT
    ditto -c -k --keepParent "$app" "$work/app.zip"
    stage="Apple notarisation"
    xcrun notarytool submit "$work/app.zip" --wait --output-format json \
      --keychain-profile polyglotic --keychain "$SIGNING_KEYCHAIN" |
      jq -e '.status == "Accepted"'
    stage="stapling"
    xcrun stapler staple "$app"
    ;;
  verify) ;;
  *) exit 2 ;;
esac
stage="ticket validation"
xcrun stapler validate "$app"
stage="Gatekeeper assessment"
spctl -a -vvv --type execute "$app"
echo "Developer ID signature, ticket and Gatekeeper checks passed" >&3
