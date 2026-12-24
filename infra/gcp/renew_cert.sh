#!/bin/bash
# After production DNS/IP cutover, obtain a new certificate and enable renewal.
set -Eeuo pipefail
hostname=${1:?expected hostname}
email=${2:?expected ACME email address}
case "$hostname" in *[!a-zA-Z0-9.-]*|'') echo 'Invalid hostname' >&2; exit 1;; esac
install -d -m 755 /etc/letsencrypt/renewal-hooks/deploy
cat > /etc/letsencrypt/renewal-hooks/deploy/sdow <<'HOOK'
#!/bin/bash
set -Eeuo pipefail
host=$(cat /etc/sdow/hostname)
if [ "$RENEWED_LINEAGE" = "/etc/letsencrypt/live/$host" ]; then
 /opt/sdow/deploy/install_tls.sh "$host" "$RENEWED_LINEAGE/fullchain.pem" "$RENEWED_LINEAGE/privkey.pem"
fi
HOOK
chmod 755 /etc/letsencrypt/renewal-hooks/deploy/sdow
printf '%s\n' "$hostname" > /etc/sdow/hostname
certbot certonly --non-interactive --agree-tos --email "$email" --webroot -w /var/www/sdow-acme -d "$hostname"
/opt/sdow/deploy/install_tls.sh "$hostname" "/etc/letsencrypt/live/$hostname/fullchain.pem" "/etc/letsencrypt/live/$hostname/privkey.pem"
systemctl enable --now certbot.timer
