#!/usr/bin/env bash
# Offscreen PySide6 on Linux. Use the host runtime when complete. Otherwise
# download and unpack Ubuntu packages privately, without root (decision 0038).
# Only environment assignments go to stdout:
#
#   bash tools/linux_qt_libs.sh "$RUNNER_TEMP/qt-libs" >> "$GITHUB_ENV"
#
# Keep DejaVu and Noto Sans for layout tests and a CJK font for Chinese and
# Japanese. Without CJK, the pinyin budgets measure a fruitless search for
# glyphs (polyglotic-hq 386). Prefer the smaller WenQuanYi Micro Hei download
# when the host doesn't already supply CJK.
set -euo pipefail

dir=$(realpath -m "$1")
mkdir -p "$dir/fontconfig"

# Probe the loader, including transitive dependencies. Ubuntu's GLib package
# changed names for time64 but the sonames used by Qt did not.
runtime_ready() {
  python3 - <<'PYTHON'
import ctypes
import sys

for library in (
    "libGL.so.1", "libEGL.so.1", "libX11.so.6", "libxcb.so.1",
    "libxkbcommon.so.0", "libfontconfig.so.1", "libfreetype.so.6",
    "libdbus-1.so.3", "libglib-2.0.so.0", "libgthread-2.0.so.0",
):
    try:
        ctypes.CDLL(library)
    except OSError as error:
        sys.exit(f"Qt libraries: {error}")
PYTHON
}

# Minimal images can provide libfontconfig without the fc-list utility.
# Check the same system tree as the private config, ignoring user fonts.
fonts_ready() {
  local fonts
  fonts=$(find /usr/share/fonts -type f -readable -size +0c -printf '%f\n') || return 1
  grep -Fxq DejaVuSans.ttf <<<"$fonts" &&
    grep -Fxq -e NotoSans-Regular.ttf -e 'NotoSans[wdth,wght].ttf' <<<"$fonts" &&
    grep -Fxq -e wqy-microhei.ttc -e NotoSansCJK-Regular.ttc <<<"$fonts"
}

emit_environment() {
  local extra_dir=${1:-}
  cat >"$dir/fonts.conf" <<EOF
<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig>
  <dir>/usr/share/fonts</dir>
  $extra_dir
  <cachedir>$dir/fontconfig</cachedir>
</fontconfig>
EOF
  echo "FONTCONFIG_FILE=$dir/fonts.conf"
  echo "QT_QPA_PLATFORM=offscreen"
}

if runtime_ready && fonts_ready; then
  echo "Qt libraries and fonts available locally" >&2
  emit_environment
  exit 0
fi

apt="$dir/apt"
mkdir -p "$apt/lists/partial" "$apt/cache/archives/partial" "$dir/root"
# Positive seconds per HTTP(S) request (765). Override to reproduce stalls
# quickly. Three retries (nonnegative count) allow brief mirror outages.
timeout_seconds=${POLYGLOTIC_APT_TIMEOUT_SECONDS:-20}
retries=3
opts=(
  -o "Dir::State::Lists=$apt/lists" -o "Dir::Cache=$apt/cache" -o "Debug::NoLocking=1"
  -o "Acquire::http::Timeout=$timeout_seconds" -o "Acquire::https::Timeout=$timeout_seconds"
  -o "Acquire::Retries=$retries"
)

# apt reads every configured repository during update, even though this script only
# downloads Ubuntu packages. Build a private view so an unrelated PPA cannot stop Qt.
source_paths=$(apt-config "${opts[@]}" shell source_list Dir::Etc::SourceList/f source_parts Dir::Etc::SourceParts/d)
eval "$source_paths"
sources=$(mktemp -d "$apt/sources.XXXXXX")
trap 'rm -r -- "$sources"' EXIT
mkdir "$sources/parts"
mirror=${POLYGLOTIC_APT_MIRROR:-}
mirror=${mirror%/}
filter_ubuntu_sources() {
  python3 - "$1" <<'PY'
import os
import re
import sys

# The archive, its country mirrors (gb.), Azure's copy (azure., which GitHub's
# Ubuntu images use: 1850 M10) and the security host.
official = re.compile(r"^https?://(?:(?:(?:[a-z]{2}|azure)\.)?archive|security)\.ubuntu\.com/ubuntu/?$")
mirror = os.environ.get("POLYGLOTIC_APT_MIRROR", "")

def uri(value: str) -> str:
    return mirror if mirror else value

text = open(sys.argv[1], encoding="utf-8").read()
if sys.argv[1].endswith(".sources"):
    for stanza in re.split(r"\n[ \t]*\n", text):
        if not stanza.strip():
            continue
        lines = stanza.splitlines()
        fields: list[tuple[str, str, list[str]]] = []
        for line in lines:
            if line[:1].isspace() and fields:
                fields[-1][2].append(line)
            elif ":" in line:
                name, value = line.split(":", 1)
                fields.append((name, value, []))
        found = False
        rendered: list[str] = []
        for name, value, continuations in fields:
            if name.lower() != "uris":
                rendered.append(f"{name}:{value}" + ("\n" + "\n".join(continuations) if continuations else ""))
                continue
            tokens = value.split() + [token for line in continuations for token in line.split()]
            kept = [uri(token) for token in tokens if official.fullmatch(token)]
            if kept:
                found = True
                rendered.append(f"{name}: {' '.join(kept)}")
        if found:
            print("\n".join(rendered), end="\n\n")
else:
    for line in text.splitlines():
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        tokens = stripped.split()
        if not tokens or tokens[0] not in {"deb", "deb-src"}:
            continue
        index = 1
        if index < len(tokens) and tokens[index].startswith("["):
            while index < len(tokens) and not tokens[index].endswith("]"):
                index += 1
            index += 1
        if index < len(tokens) and official.fullmatch(tokens[index]):
            tokens[index] = uri(tokens[index])
            print(" ".join(tokens))
PY
}
opts+=(-o "Dir::Etc::SourceParts=$sources/parts" -o "Dir::Etc::SourceList=$sources/sources.list")
wanted=(libgl1 libegl1 libxkbcommon0 libfontconfig1 libdbus-1-3 libx11-6 libxcb1 libfreetype6 fonts-dejavu-core fonts-noto-core fonts-wqy-microhei)

# Positive wall-clock seconds for each mirror's update and downloads. The cap
# leaves time for one fallback and unpacking inside the public workflow's 8 minutes.
wall_seconds=${POLYGLOTIC_APT_WALL_SECONDS:-150}
if [[ ! $wall_seconds =~ ^[0-9]+$ ]] || ((wall_seconds < 1 || wall_seconds > 240)); then
  echo "POLYGLOTIC_APT_WALL_SECONDS must be a positive number no greater than 240" >&2
  exit 2
fi

apt_attempt() {
  local attempt_mirror=$1 source package
  export POLYGLOTIC_APT_MIRROR="$attempt_mirror"
  rm -f -- "$sources/sources.list" "$sources/parts"/*
  if [[ -f ${source_list:-} ]]; then
    filter_ubuntu_sources "$source_list" >"$sources/sources.list"
  else
    : >"$sources/sources.list"
  fi
  if [[ -d ${source_parts:-} ]]; then
    for source in "${source_parts%/}"/*.list "${source_parts%/}"/*.sources; do
      [[ -f $source ]] || continue
      filter_ubuntu_sources "$source" >"$sources/parts/${source##*/}"
    done
  fi

  # Treat failed downloads as errors even when apt can reuse older indexes.
  apt-get "${opts[@]}" -o APT::Update::Error-Mode=any -qq update >&2
  # Ask the freshly updated private indexes for the concrete GLib package.
  # On time64 releases the old name can be a virtual package.
  if apt-cache "${opts[@]}" show libglib2.0-0t64 >"$apt/glib" 2>/dev/null &&
    grep -qx 'Package: libglib2.0-0t64' "$apt/glib"; then
    wanted+=(libglib2.0-0t64)
  else
    wanted+=(libglib2.0-0)
  fi
  # Into a file first: a failure inside `< <(...)` would leave a short list
  # (no CJK font) and an exit 0 (1850 M10).
  if ! apt-cache "${opts[@]}" depends --recurse --no-recommends --no-suggests \
    --no-conflicts --no-breaks --no-replaces --no-enhances "${wanted[@]}" >"$apt/depends"; then
    echo "Qt libraries: apt-cache could not list the packages' dependencies" >&2
    return 1
  fi
  mapfile -t closure < <(grep -E '^[a-z0-9]' "$apt/depends" | grep -v ':i386$' | sort -u)
  missing=()
  for package in "${closure[@]}"; do
    if ! dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -q "install ok installed"; then
      missing+=("$package")
    fi
  done
  printf '%s\n' "${missing[@]}" >"$apt/missing"
  if ((${#missing[@]})); then
    (cd "$apt" && apt-get "${opts[@]}" -qq download "${missing[@]}" >&2)
  fi
}

run_attempt() {
  local attempt_mirror=$1 command
  printf -v command '%s\n' "set -euo pipefail" \
    "$(declare -f filter_ubuntu_sources apt_attempt)" \
    "$(declare -p apt sources source_list source_parts opts wanted)" \
    "apt_attempt \"\$1\""
  timeout --kill-after=1s "${wall_seconds}s" bash -c "$command" bash "$attempt_mirror"
}

if run_attempt "$mirror"; then
  :
else
  primary_name=${mirror:-image sources}
  # The fallback is worth its wall time only on another host: when every
  # source the first attempt used is already on archive.ubuntu.com, it would
  # retry the host that just failed (1850 L6). Sources that also name another
  # host (security.ubuntu.com on stock images) still fall back, because the
  # fallback moves them all onto the archive. The first attempt's sources are
  # still in $sources.
  hosts=$(grep -rhoE '://[^/[:space:]]+' "$sources" | sort -u || true)
  if [[ $hosts == '://archive.ubuntu.com' ]]; then
    echo "Qt libraries: $primary_name failed within $wall_seconds s, and the fallback (archive.ubuntu.com) is the host that failed, so it was not retried" >&2
    exit 1
  fi
  rm -rf -- "$apt/lists" "$apt/cache/archives"
  rm -f -- "$apt"/*.deb "$apt/missing"
  mkdir -p "$apt/lists/partial" "$apt/cache/archives/partial"
  fallback=http://archive.ubuntu.com/ubuntu
  if run_attempt "$fallback"; then
    :
  else
    echo "Qt libraries: both mirrors failed within $wall_seconds s each ($primary_name, archive.ubuntu.com)" >&2
    exit 1
  fi
fi

mapfile -t missing <"$apt/missing"
for deb in "$apt"/*.deb; do
  [[ -f $deb ]] || continue
  dpkg-deb -x "$deb" "$dir/root"
done
echo "Unpacked for Qt: ${missing[*]:-nothing - the image has them}" >&2

arch="$(uname -m)-linux-gnu"  # x86_64-linux-gnu, aarch64-linux-gnu
echo "LD_LIBRARY_PATH=$dir/root/usr/lib/$arch:$dir/root/lib/$arch${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
emit_environment "<dir>$dir/root/usr/share/fonts</dir>"
