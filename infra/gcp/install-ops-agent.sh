#!/bin/bash
# Configuration is installed before the package, which can start automatically.
set -Eeuo pipefail
export DEBIAN_FRONTEND=noninteractive
if ! dpkg-query -W -f='${Status}' google-cloud-ops-agent 2>/dev/null | grep -q '^install ok installed$'; then
  # The package owns config.yaml; keep our preinstalled privacy configuration.
  apt_config=$(mktemp)
  trap 'rm -f "$apt_config"' EXIT
  printf 'Dpkg::Options { "--force-confold"; };\n' > "$apt_config"
  export APT_CONFIG="$apt_config"
  bash /usr/local/lib/sdow/google-ops-agent-repo.sh --also-install --version='2.*.*'
fi
systemctl enable --now google-cloud-ops-agent.service
