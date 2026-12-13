#!/usr/bin/env bash
# Build PJSIP with Python bindings (pjsua2) for the *current* Python interpreter.
#
# Requirements: gcc/clang, make, swig (>= 4), python3 headers, OpenSSL headers
#   Debian/Ubuntu: apt install build-essential swig python3-dev libssl-dev libasound2-dev
#   Fedora/RHEL:   dnf install gcc gcc-c++ make swig python3-devel openssl-devel alsa-lib-devel
#   macOS:         xcode-select --install && brew install swig openssl@3
#
# Usage:   bash scripts/build_pjsip.sh            (installs pjsua2 into the active Python)
# Env:     PJSIP_VERSION (default 2.15.1), BUILD_DIR (default /tmp/pjproject-$PJSIP_VERSION),
#          PYTHON (default python3), JOBS (default: CPU count)
set -euo pipefail

PJSIP_VERSION="${PJSIP_VERSION:-2.15.1}"
BUILD_DIR="${BUILD_DIR:-/tmp/pjproject-${PJSIP_VERSION}}"
PYTHON="${PYTHON:-python3}"
JOBS="${JOBS:-$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 2)}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

for tool in git make swig "$PYTHON"; do
    command -v "$tool" >/dev/null || { echo "ERROR: $tool not found (see the requirements above)"; exit 1; }
done

echo "== Building PJSIP ${PJSIP_VERSION} for $("$PYTHON" --version) in ${BUILD_DIR}"
if [ ! -d "${BUILD_DIR}/.git" ]; then
    git clone --depth 1 --branch "${PJSIP_VERSION}" https://github.com/pjsip/pjproject.git "${BUILD_DIR}"
fi
cd "${BUILD_DIR}"

# Raised limits for load testing (see scripts/config_site.h)
cp "${SCRIPT_DIR}/config_site.h" pjlib/include/pj/config_site.h

# Static libraries built with -fPIC are linked into _pjsua2.so: the module is self-contained
# (no make install, no LD_LIBRARY_PATH), so it also works for a non-root user's virtualenv.
CONFIGURE_ARGS=(--disable-video --disable-libwebrtc --with-openssl)
EXTRA_CFLAGS=""
if [ "$(uname)" = "Darwin" ] && command -v brew >/dev/null; then
    CONFIGURE_ARGS=(--disable-video --with-ssl="$(brew --prefix openssl@3)")
elif [ "$(uname)" = "Linux" ]; then
    # epoll: no FD_SETSIZE (1024) limit on sockets; see scripts/config_site.h
    CONFIGURE_ARGS+=(--enable-epoll)
    EXTRA_CFLAGS="-DPHONESIMUL_EPOLL=1"
fi
CFLAGS="${CFLAGS:-} -fPIC -O2 ${EXTRA_CFLAGS}" CXXFLAGS="${CXXFLAGS:-} -fPIC -O2 ${EXTRA_CFLAGS}" \
    ./configure "${CONFIGURE_ARGS[@]}"
make dep
make -j"${JOBS}"

cd pjsip-apps/src/swig/python
# Only the SWIG step comes from PJSIP's Makefile: it runs SWIG with -c++ -threads (-threads:
# release the GIL inside PJSIP calls so other Python threads keep running). Do not override
# SWIG_FLAGS: that drops -c++. Plain `make` would also run `python setup.py build`, which needs
# setuptools in the target environment (a fresh Python 3.12+ venv has none); pip brings its own.
make PYTHON_EXE="$PYTHON" pjsua2_wrap.cpp
"$PYTHON" -m pip install .

echo "== Verifying"
cd /   # import the installed module, not this folder's pjsua2.py
"$PYTHON" -c "import pjsua2 as pj; print('pjsua2', pj.Endpoint().libVersion().full)"
echo "== Done. Run: phonesimul version"
