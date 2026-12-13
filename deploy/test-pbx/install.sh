#!/usr/bin/env bash
# Install and configure the PhoneSimul local test PBX (Asterisk) on Debian/Ubuntu or WSL.
# Run as root:  sudo bash deploy/test-pbx/install.sh       (WSL: wsl -u root bash deploy/test-pbx/install.sh)
# Safe to rerun: keeps the generated password, backs up the original configs once.
#   install.sh --check   changes nothing; exits 0 if the installed setup is current (same configs as
#                        this folder, certificate valid for the current IP), 1 if a rerun is needed.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ETC=/etc/asterisk
PASSFILE="$ETC/phonesimul-test-password"

[ "$(id -u)" = "0" ] || { echo "ERROR: run as root (sudo)"; exit 1; }

if [ "${1:-}" = "--check" ]; then
    command -v asterisk >/dev/null && command -v openssl >/dev/null && [ -s "$PASSFILE" ] || exit 1
    cmp -s "$HERE/extensions.conf" "$ETC/extensions.conf" || exit 1
    sed "s/@PASSWORD@/$(cat "$PASSFILE")/" "$HERE/pjsip.conf" | cmp -s - "$ETC/pjsip.conf" || exit 1
    openssl x509 -in "$ETC/keys/phonesimul-test.crt" -noout -checkip "$(hostname -I | awk '{print $1}')" \
        2>/dev/null | grep -q "does match" || exit 1
    exit 0
fi

if ! command -v asterisk >/dev/null || ! command -v openssl >/dev/null; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -q
    apt-get install -y -q asterisk asterisk-core-sounds-en openssl
fi

# One random password for both test extensions, generated on the first run
if [ ! -s "$PASSFILE" ]; then
    # Finite input: "tr </dev/urandom | head" dies of SIGPIPE under pipefail
    head -c 512 /dev/urandom | LC_ALL=C tr -dc 'A-Za-z0-9' | cut -c1-16 >"$PASSFILE"
fi
chmod 600 "$PASSFILE"
PASSWORD="$(cat "$PASSFILE")"

# Self-signed TLS certificate for transport-tls (port 5061). Its SAN lists this machine's current
# addresses; it is regenerated when the primary address changes (WSL gets a new IP after a reboot),
# so clients can verify it with the certificate itself as the CA file.
KEYDIR="$ETC/keys"
CERT="$KEYDIR/phonesimul-test.crt"
KEY="$KEYDIR/phonesimul-test.key"
IP="$(hostname -I | awk '{print $1}')"
mkdir -p "$KEYDIR"
if [ ! -s "$CERT" ] || ! openssl x509 -in "$CERT" -noout -checkip "$IP" | grep -q "does match"; then
    SAN="DNS:localhost,IP:127.0.0.1"
    for a in $(hostname -I); do SAN="$SAN,IP:$a"; done
    openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj "/CN=PhoneSimul test PBX" \
        -addext "subjectAltName=$SAN" -addext "basicConstraints=critical,CA:TRUE" \
        -keyout "$KEY" -out "$CERT" 2>/dev/null
fi
chown asterisk:asterisk "$KEY" "$CERT" 2>/dev/null || true
chmod 640 "$KEY"
chmod 644 "$CERT"

for f in pjsip.conf extensions.conf; do
    [ -e "$ETC/$f.orig" ] || cp "$ETC/$f" "$ETC/$f.orig"
done
sed "s/@PASSWORD@/$PASSWORD/" "$HERE/pjsip.conf" >"$ETC/pjsip.conf"
cp "$HERE/extensions.conf" "$ETC/extensions.conf"
chown asterisk:asterisk "$ETC/pjsip.conf" "$ETC/extensions.conf" 2>/dev/null || true
chmod 640 "$ETC/pjsip.conf"

# The legacy chan_sip driver would also try to own port 5060. The line must be in the [modules]
# section (appending to the file puts it in the last section, where Asterisk ignores it).
if [ -e "$ETC/modules.conf" ]; then
    sed -i '/^noload => chan_sip\.so/d' "$ETC/modules.conf"
    sed -i '/^\[modules\]/a noload => chan_sip.so' "$ETC/modules.conf"
fi

# /proc, not ps: procps warns about the terminal size when run from wsl.exe without a console
if command -v systemctl >/dev/null && [ "$(cat /proc/1/comm 2>/dev/null)" = "systemd" ]; then
    systemctl enable --now asterisk >/dev/null 2>&1 || true
    systemctl restart asterisk
else
    service asterisk restart
fi

for _ in $(seq 1 20); do
    asterisk -rx "pjsip show transports" 2>/dev/null | grep -q transport-udp && break
    sleep 0.5
done
asterisk -rx "pjsip show endpoints" | grep -E "Endpoint: +100[123]" || { echo "ERROR: endpoints not loaded"; exit 1; }
asterisk -rx "pjsip show transports" | grep -q transport-tls || echo "WARNING: transport-tls not loaded (check $CERT)"
echo "OK test PBX ready on $IP: UDP/TCP 5060, TLS 5061  (extensions 1001/1002, 1003 = SRTP only)"
