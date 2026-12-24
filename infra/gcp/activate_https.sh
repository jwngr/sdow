#!/bin/bash
# Run only on a candidate VM after securely placing its certificate and key.
set -Eeuo pipefail
hostname=${1:?expected hostname}
case "$hostname" in *[!a-zA-Z0-9.-]*|'') echo 'Invalid hostname' >&2; exit 1;; esac
cert=/etc/sdow/tls/current/fullchain.pem
key=/etc/sdow/tls/current/privkey.pem
[ -s "$cert" ] && [ -s "$key" ]
openssl x509 -in "$cert" -noout -checkend 86400 >/dev/null
openssl x509 -in "$cert" -noout -checkhost "$hostname" | grep -q 'does match certificate'
openssl verify -CApath /etc/ssl/certs -untrusted "$cert" "$cert" >/dev/null
cert_pub=$(openssl x509 -in "$cert" -pubkey -noout | openssl pkey -pubin -outform DER | openssl dgst -sha256)
key_pub=$(openssl pkey -in "$key" -pubout -outform DER | openssl dgst -sha256)
[ "$cert_pub" = "$key_pub" ]
chmod 600 "$key"
sed "s/__HOST_PLACEHOLDER__/$hostname/g" /opt/sdow/deploy/nginx-https.conf > /etc/nginx/sites-available/sdow-https
ln -sfn /etc/nginx/sites-available/sdow-https /etc/nginx/sites-enabled/sdow-https
if ! nginx -t; then
 rm -f /etc/nginx/sites-enabled/sdow-https
 nginx -t && systemctl reload nginx || true
 exit 1
fi
systemctl reload nginx
