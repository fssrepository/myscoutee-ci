#!/usr/bin/env bash
set -euo pipefail
umask 077
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"
# GitLab owns the Terraform HTTP state needed to create the optional bridge.
# Bootstrap on loopback if that bridge does not exist yet. Keep the requested
# listener in .env so a subsequent "up" after provisioning can enable it.
compose_files=()
if [[ "${1:-}" == up || "${1:-}" == start ]]; then
  bridge_status="$(docker compose config --format json | python3 -c '
import json, subprocess, sys
ports = json.load(sys.stdin)["services"]["gitlab"].get("ports", [])
ips = {p["host_ip"] for p in ports if p.get("host_ip") not in (None, "127.0.0.1", "::1")}
if ips:
    active = {a["local"] for nic in json.loads(subprocess.check_output(["ip", "-j", "address"]))
              for a in nic.get("addr_info", [])}
    if ips - active:
        print("missing")
')"
  if [[ "$bridge_status" == missing ]]; then
    echo 'KVM listener unavailable. Using loopback. Run lab.sh up again after starting the bridge.' >&2
    compose_files=(-f compose.yaml)
  fi
fi
case "${1:-help}" in
  init)
    python3 - "$root" <<'PY'
import os, pathlib, secrets, sys
root = pathlib.Path(sys.argv[1])
env = root / '.env'
if env.exists():
    print('.env already exists; preserved.'); sys.exit(0)
state = root / '.local/state'
state.mkdir(parents=True, exist_ok=True, mode=0o700)
state.chmod(0o700)
for name in ('gitlab/config', 'gitlab/logs', 'gitlab/data', 'runner'):
    (state/name).mkdir(parents=True, exist_ok=True, mode=0o700)
password = state/'root-password'
if not password.exists():
    with password.open('x') as stream: stream.write(secrets.token_urlsafe(36)+'\n')
password.chmod(0o600)
content = (root/'.env.example').read_text().replace('LAB_STATE_DIR=\n', "LAB_STATE_DIR='"+str(state)+"'\n")
with env.open('x') as stream: stream.write(content)
env.chmod(0o600)
print('Local configuration and Git-ignored state initialized; no credentials printed.')
PY
    ;;
  up) docker compose "${compose_files[@]}" up -d gitlab ;;
  status) docker compose --profile runner ps ;;
  stop) docker compose --profile runner stop ;;
  start)
    if (( ${#compose_files[@]} )); then
      docker compose "${compose_files[@]}" up -d gitlab
    fi
    docker compose "${compose_files[@]}" --profile runner start
    ;;
  provision) python3 scripts/provision.py ;;
  *) printf '%s\n' 'Usage: scripts/lab.sh {init|up|status|stop|start|provision}' ;;
esac
