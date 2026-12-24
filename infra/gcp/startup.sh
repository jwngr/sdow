#!/bin/bash
# Initial provisioning and cached reboot path; all artifacts are immutable and verified.
set -Eeuo pipefail
exec > >(tee -a /var/log/sdow-bootstrap.log) 2>&1
exec 9>/run/sdow-bootstrap.lock
flock 9
export DEBIAN_FRONTEND=noninteractive
export SDOW_ARTIFACT_BUCKET='__ARTIFACT_BUCKET__'
export SDOW_BILLING_PROJECT='__BILLING_PROJECT__'
export SDOW_ARTIFACT_BILLING_PROJECT='__ARTIFACT_BILLING_PROJECT__'
export SDOW_APP_SHA256='__APP_SHA256__'
export SDOW_GRAPH_SHA256='__GRAPH_SHA256__'
export SDOW_METADATA_SHA256='__METADATA_SHA256__'
export SDOW_ALLOW_EMPTY_HISTORY='__ALLOW_EMPTY_HISTORY__'
export SDOW_HOSTNAME='__SDOW_HOSTNAME__'
export SDOW_BACKUP_BUCKET='__BACKUP_BUCKET__'
export SDOW_BACKUP_BILLING_PROJECT='__BACKUP_BILLING_PROJECT__'
export SDOW_BACKUP_ACL_MODE='__BACKUP_ACL_MODE__'
started=$(date +%s)
# A completed install contains checksum-verified immutable files. On reboot, check
# identity and size without transferring or reading the full graph from storage.
if python3 - <<'PY'
import json, os
from pathlib import Path
try:
 m=json.loads(Path('/opt/sdow/.ready').read_text())
 expected={'app':os.environ['SDOW_APP_SHA256'],'graph':os.environ['SDOW_GRAPH_SHA256'],'metadata':os.environ['SDOW_METADATA_SHA256']}
 assert m['digests']==expected
 for name in ('graph.bin','metadata.sqlite'):
  assert (Path('/opt/sdow/data')/name).stat().st_size==m['sizes'][name]
 assert Path('/opt/sdow/rust-search').is_file() and Path('/opt/sdow/venv/bin/gunicorn').is_file()
except (OSError,ValueError,KeyError,AssertionError):
 raise SystemExit(1)
PY
then
 echo "DATASET_REUSED $(date -u +%FT%TZ)"
 if [ -s /var/lib/sdow/searches.sqlite ]; then
  systemctl reset-failed sdow-trial.service || true
  systemctl start sdow-trial.service
 else
  echo "HISTORY_RESTORE_REQUIRED"
 fi
 exit 0
fi
# Never serve a partially replaced or mismatched dataset during provisioning.
systemctl stop sdow-trial.service 2>/dev/null || true
rm -f /opt/sdow/.ready
apt-get update -qq
apt-get install -y -qq --no-install-recommends python3 python3-venv rustc gcc ca-certificates curl nginx certbot openssl
install -d -m 755 /opt/sdow /opt/sdow/data
install -d -m 700 /var/lib/sdow
install -d -m 755 /var/lib/sdow-control /var/www/sdow-acme /etc/sdow/tls
python3 - <<'PY'
import hashlib,json,os,time,urllib.parse,urllib.request
from pathlib import Path
bucket=os.environ['SDOW_ARTIFACT_BUCKET']
files=[('app.tar.gz',os.environ['SDOW_APP_SHA256']),('graph.bin',os.environ['SDOW_GRAPH_SHA256']),('metadata.sqlite',os.environ['SDOW_METADATA_SHA256'])]
for name,expected in files:
 dest=(Path('/opt/sdow') if name=='app.tar.gz' else Path('/opt/sdow/data'))/name
 tmp=dest.with_name(dest.name+'.partial')
 for attempt in range(6):
  try:
   req=urllib.request.Request('http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token',headers={'Metadata-Flavor':'Google'})
   with urllib.request.urlopen(req,timeout=15) as r:token=json.load(r)['access_token']
   url='https://storage.googleapis.com/download/storage/v1/b/'+urllib.parse.quote(bucket,safe='')+'/o/'+urllib.parse.quote(name,safe='')+'?alt=media'
   if os.environ['SDOW_ARTIFACT_BILLING_PROJECT']:
    url+='&'+urllib.parse.urlencode({'userProject':os.environ['SDOW_ARTIFACT_BILLING_PROJECT']})
   req=urllib.request.Request(url,headers={'Authorization':'Bearer '+token});h=hashlib.sha256()
   with urllib.request.urlopen(req,timeout=90) as src,tmp.open('wb') as out:
    while chunk:=src.read(4*1024*1024):out.write(chunk);h.update(chunk)
    out.flush();os.fsync(out.fileno())
   if h.hexdigest()!=expected:raise RuntimeError('artifact checksum mismatch: '+name)
   os.replace(tmp,dest);print('ARTIFACT_DOWNLOADED',name,dest.stat().st_size,flush=True);break
  except Exception:
   tmp.unlink(missing_ok=True)
   if attempt==5:raise
   time.sleep(5*(attempt+1))
PY
tar -xzf /opt/sdow/app.tar.gz -C /opt/sdow
test -f /opt/sdow/deploy/nginx-http.conf
sed "s/__HOST_PLACEHOLDER__/$SDOW_HOSTNAME/g" /opt/sdow/deploy/nginx-http.conf > /etc/nginx/sites-available/sdow-http
ln -sfn /etc/nginx/sites-available/sdow-http /etc/nginx/sites-enabled/sdow-http
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl enable --now nginx
python3 -m venv /opt/sdow/venv
/opt/sdow/venv/bin/pip install --disable-pip-version-check flask==3.1.3 flask-compress==1.24 flask-cors==6.0.5 google-cloud-logging==3.16.1 gunicorn==26.0.0 requests==2.34.2
rustc --edition=2021 -O /opt/sdow/rust_search.rs -o /opt/sdow/rust-search
if ! id sdowtrial >/dev/null 2>&1; then useradd --system --home-dir /var/lib/sdow --shell /usr/sbin/nologin sdowtrial; fi
if [ ! -e /var/lib/sdow/searches.sqlite ] && [ "$SDOW_ALLOW_EMPTY_HISTORY" = "1" ]; then
 /opt/sdow/venv/bin/python - <<'PY'
import sqlite3
from pathlib import Path
with sqlite3.connect('/var/lib/sdow/searches.sqlite') as db:db.executescript(Path('/opt/sdow/createSearchesTable.sql').read_text())
PY
fi
chown -R sdowtrial:sdowtrial /var/lib/sdow
cat > /etc/systemd/system/sdow-trial.service <<'UNIT'
[Unit]
Description=Private SDOW Rust service
After=network-online.target
ConditionPathExists=/opt/sdow/.ready
ConditionPathExists=/var/lib/sdow/searches.sqlite
[Service]
User=sdowtrial
WorkingDirectory=/opt/sdow
Environment=SDOW_DATA_DIR=/opt/sdow/data
Environment=SDOW_SEARCHES_DATABASE=/var/lib/sdow/searches.sqlite
Environment=SDOW_OFFLINE=__SDOW_OFFLINE__
Environment=SDOW_NATIVE_SEARCH_BINARY=/opt/sdow/rust-search
Environment=SDOW_NATIVE_SEARCH_WORKERS=1
Environment=SDOW_NATIVE_MAX_WORKER_MIB=256
Environment=SDOW_NATIVE_MAX_POOL_MIB=384
Environment=SDOW_NATIVE_TIMEOUT_SECONDS=30
ExecStartPre=/usr/bin/test -f /opt/sdow/.ready
ExecStartPre=/usr/bin/test -s /var/lib/sdow/searches.sqlite
ExecStart=/opt/sdow/venv/bin/gunicorn 'sdow.server:load_app("prod")' --access-logfile - --error-logfile - --workers 1 --worker-class gthread --threads 2 --bind 127.0.0.1:8000 --timeout 60
Restart=on-failure
TimeoutStopSec=75
[Install]
WantedBy=multi-user.target
UNIT
if [ -n "$SDOW_BACKUP_BUCKET" ]; then
 cat > /etc/systemd/system/sdow-backup.service <<UNIT
[Unit]
Description=Private, consistent SDOW history backup
[Service]
Type=oneshot
User=sdowtrial
Environment=SDOW_HISTORY_PATH=/var/lib/sdow/searches.sqlite
Environment=SDOW_BACKUP_WORKDIR=/var/lib/sdow
Environment=SDOW_BACKUP_BUCKET=$SDOW_BACKUP_BUCKET
Environment=SDOW_BILLING_PROJECT=$SDOW_BACKUP_BILLING_PROJECT
Environment=SDOW_BACKUP_ACL_MODE=$SDOW_BACKUP_ACL_MODE
ExecStart=/usr/bin/flock --nonblock /var/lib/sdow/.backup.lock /opt/sdow/venv/bin/python /opt/sdow/deploy/backup_history.py
UNIT
 cat > /etc/systemd/system/sdow-scheduled-backup.service <<'UNIT'
[Unit]
Description=Run SDOW scheduled backup only on the active machine
[Service]
Type=oneshot
ExecStart=/usr/bin/systemctl start sdow-backup.service
UNIT
 cat > /etc/systemd/system/sdow-backup.timer <<'UNIT'
[Unit]
Description=Weekly SDOW history backup
[Timer]
OnCalendar=Sun 06:00:00 UTC
Persistent=true
RandomizedDelaySec=10m
Unit=sdow-scheduled-backup.service
[Install]
WantedBy=timers.target
UNIT
 cat > /etc/systemd/system/sdow-health.service <<'UNIT'
[Unit]
Description=Check SDOW health and backup freshness
[Service]
Type=oneshot
ExecStart=/opt/sdow/venv/bin/python /opt/sdow/deploy/health_check.py
UNIT
 cat > /etc/systemd/system/sdow-health.timer <<'UNIT'
[Unit]
Description=Periodic SDOW health check
[Timer]
OnBootSec=3m
OnUnitActiveSec=5m
[Install]
WantedBy=timers.target
UNIT
fi
python3 - <<'PY'
import json,os
from pathlib import Path
p=Path('/opt/sdow');d=p/'data';tmp=p/'.ready.partial'
m={'digests':{'app':os.environ['SDOW_APP_SHA256'],'graph':os.environ['SDOW_GRAPH_SHA256'],'metadata':os.environ['SDOW_METADATA_SHA256']},'sizes':{n:(d/n).stat().st_size for n in ('graph.bin','metadata.sqlite')}}
tmp.write_text(json.dumps(m));os.replace(tmp,p/'.ready')
PY
systemctl daemon-reload
systemctl reset-failed sdow-trial.service || true
systemctl enable sdow-trial.service
if [ -n "$SDOW_BACKUP_BUCKET" ]; then
 systemctl enable --now sdow-backup.timer sdow-health.timer
fi
if [ -s /var/lib/sdow/searches.sqlite ]; then
 systemctl start sdow-trial.service
else
 echo "HISTORY_RESTORE_REQUIRED"
fi
printf 'BOOTSTRAP_COMPLETE seconds=%s\n' "$(( $(date +%s)-started ))"
