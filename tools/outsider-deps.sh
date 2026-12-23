#!/bin/sh
# System packages for the outsider route (Debian 13 and Ubuntu 24.04).
#
# Single source: the README tells a newcomer to run this file, and
# .github/workflows/outsider-route.yml runs the same file, so the installed
# list can never drift apart. The system python3 is never touched: Ubuntu
# gets its own 3.13 next to the stock one, and tools/outsider-venv.sh makes
# the virtualenv that make and bin/weave use. Must run as root:
#   sudo tools/outsider-deps.sh
set -eu
if [ "$(id -u)" -ne 0 ]; then
  echo "run as root: sudo $0" >&2
  exit 1
fi
if [ -r /etc/os-release ]; then
  # shellcheck disable=SC1091
  . /etc/os-release
else
  echo "cannot tell this Linux apart (/etc/os-release is missing)" >&2
  exit 1
fi
export DEBIAN_FRONTEND=noninteractive
apt-get update
# git, gcc, g++ and make build the C parts (libc6-dev is what gcc needs for
# its headers); fonts-noto-cjk draws CJK text in pictures; nodejs runs the
# workbench's front-end checks.
apt-get install -y git gcc g++ make libc6-dev ca-certificates fonts-noto-cjk nodejs
case "${ID:-}-${VERSION_ID:-}" in
  debian-13)
    # Its python3 is 3.13 already: only the venv module is missing.
    apt-get install -y python3 python3-venv
    ;;
  ubuntu-24.04)
    # Its stock python3 is 3.12, which stays exactly as it is: 3.13 comes
    # from deadsnakes next to it (never update-alternatives, so apt-get
    # update and add-apt-repository keep working).
    apt-get install -y software-properties-common
    add-apt-repository -y ppa:deadsnakes/ppa
    apt-get update
    apt-get install -y python3.13 python3.13-venv
    ;;
  *)
    echo "this script knows Debian 13 and Ubuntu 24.04 only (saw ${ID:-?} ${VERSION_ID:-?})" >&2
    exit 1
    ;;
esac
