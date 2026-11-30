#!/usr/bin/env bash
# One-time: create a local code-signing identity so every rebuild of Wakari Capture has the same
# signature. Without it the app is ad-hoc signed, every build looks like a new app to macOS, and
# you get asked again for Keychain (and microphone) access after each update.
#
# Creates a self-signed certificate "Wakari Local Signing" in your login keychain. It is only used
# to sign apps you build yourself on this Mac. Remove it any time in Keychain Access.
#   scripts/setup-signing.sh [keychain]   # default: login keychain
set -euo pipefail

NAME="${WAKARI_SIGN_IDENTITY:-Wakari Local Signing}"
KEYCHAIN="${1:-$HOME/Library/Keychains/login.keychain-db}"

if security find-certificate -c "$NAME" "$KEYCHAIN" >/dev/null 2>&1; then
  echo "\"$NAME\" already exists in $KEYCHAIN. Nothing to do."
  exit 0
fi

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

cat > "$WORK/cert.cnf" <<CNF
[ req ]
distinguished_name = dn
x509_extensions = ext
prompt = no
[ dn ]
CN = $NAME
[ ext ]
basicConstraints = critical,CA:false
keyUsage = critical,digitalSignature
extendedKeyUsage = critical,codeSigning
CNF

openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
  -keyout "$WORK/key.pem" -out "$WORK/cert.pem" -config "$WORK/cert.cnf" 2>/dev/null
PASS="$(openssl rand -hex 16)"
openssl pkcs12 -export -inkey "$WORK/key.pem" -in "$WORK/cert.pem" \
  -name "$NAME" -passout "pass:$PASS" -out "$WORK/identity.p12" \
  -keypbe PBE-SHA1-3DES -certpbe PBE-SHA1-3DES -macalg sha1 2>/dev/null

# -T lets codesign use the private key without asking each time.
security import "$WORK/identity.p12" -k "$KEYCHAIN" -P "$PASS" -T /usr/bin/codesign >/dev/null

echo "Created \"$NAME\". scripts/build-app.sh will now sign with it."
echo "The next install asks for Keychain/microphone access one last time; choose Always Allow."
