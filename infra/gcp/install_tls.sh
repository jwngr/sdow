#!/bin/bash
# Install a verified certificate/key pair without exposing the private key in metadata.
set -Eeuo pipefail
hostname=${1:?expected hostname}
source_cert=${2:?expected certificate chain path}
source_key=${3:?expected private key path}
case "$hostname" in *[!a-zA-Z0-9.-]*|'') echo 'Invalid hostname' >&2; exit 1;; esac
install -d -m 700 /etc/sdow/tls/releases
exec 9>/run/sdow-tls-install.lock
flock 9
release=$(mktemp -d /etc/sdow/tls/releases/cert.XXXXXXXX)
previous=$(readlink /etc/sdow/tls/current || true)
changed=0
cleanup() {
 if [ "$changed" = 1 ]; then
  if [ -n "$previous" ]; then ln -s "$previous" /etc/sdow/tls/current.rollback; mv -Tf /etc/sdow/tls/current.rollback /etc/sdow/tls/current; else rm -f /etc/sdow/tls/current; fi
  nginx -t >/dev/null 2>&1 && systemctl reload nginx || true
 fi
 # Never remove a release still referenced by current, even if rollback failed.
 if [ "$(readlink /etc/sdow/tls/current || true)" != "$release" ]; then
  rm -rf -- "$release"
 fi
 rm -f /etc/sdow/tls/current.new
}
trap cleanup EXIT
install -m 644 "$source_cert" "$release/fullchain.pem"
install -m 600 "$source_key" "$release/privkey.pem"
openssl x509 -in "$release/fullchain.pem" -noout -checkend 86400 >/dev/null
openssl x509 -in "$release/fullchain.pem" -noout -checkhost "$hostname" | grep -q 'does match certificate'
openssl verify -CApath /etc/ssl/certs -untrusted "$release/fullchain.pem" "$release/fullchain.pem" >/dev/null
cert_pub=$(openssl x509 -in "$release/fullchain.pem" -pubkey -noout | openssl pkey -pubin -outform DER | openssl dgst -sha256)
key_pub=$(openssl pkey -in "$release/privkey.pem" -pubout -outform DER | openssl dgst -sha256)
[ "$cert_pub" = "$key_pub" ]
ln -s "$release" /etc/sdow/tls/current.new
mv -Tf /etc/sdow/tls/current.new /etc/sdow/tls/current
changed=1
/opt/sdow/deploy/activate_https.sh "$hostname"
printf '%s\n' "$hostname" > /etc/sdow/hostname
changed=0
# Keep the active and immediately preceding release; remove older key copies.
for old in /etc/sdow/tls/releases/cert.*; do
 [ -d "$old" ] || continue
 [ "$old" = "$release" ] || [ "$old" = "$previous" ] || rm -rf -- "$old"
done
trap - EXIT
