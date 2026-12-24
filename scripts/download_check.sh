# SPDX-License-Identifier: GPL-2.0-only
# Sourced by scripts/update.sh (not run on its own): find out whether the
# update has to download anything and, if so, whether that is possible,
# before anything on the device is changed. Without internet the update then
# stops with a clear message instead of failing halfway in apt-get or pip.
#
# Needs from the caller: fail MESSAGE (prints and exits).

# Operating-system packages from PACKAGE_LIST that are not installed (one per line).
missing_os_packages() {
  local package_list="$1" package
  while read -r package; do
    dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -q 'install ok installed' \
      || printf '%s\n' "$package"
  done < <(sed -e 's/#.*//' -e '/^[[:space:]]*$/d' "$package_list")
}

# True if pip would have to download something for REQUIREMENTS (checked offline).
python_downloads_needed() {
  local venv_python="$1" requirements="$2"
  ! "$venv_python" -m pip install --quiet --no-index --dry-run -r "$requirements" >/dev/null 2>&1
}

# True if HOST answers on port 443 within a few seconds.
host_reachable() {
  local python="$1" host="$2"
  "$python" -c 'import socket, sys; socket.create_connection((sys.argv[1], 443), 5).close()' \
    "$host" >/dev/null 2>&1
}

# Stop the update before any change if it needs downloads that cannot be made.
check_downloads_possible() {
  local package_list="$1" requirements="$2" venv_python="$3"
  local missing
  missing="$(missing_os_packages "$package_list" | tr '\n' ' ')"
  if [[ -n "${missing// /}" ]]; then
    apt-get update -qq >/dev/null 2>&1 \
      || fail "The update must install packages (${missing% }) but the package sources cannot be reached. Connect the player to the internet and run the update again; nothing has been changed."
  fi
  if python_downloads_needed "$venv_python" "$requirements"; then
    host_reachable "$venv_python" pypi.org \
      || fail 'The update must download Python packages but pypi.org cannot be reached. Connect the player to the internet and run the update again; nothing has been changed.'
  fi
}
