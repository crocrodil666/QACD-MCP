#!/usr/bin/env bash
# QACD box bootstrap (Kali / Debian / Ubuntu).
#
#   sudo bash scripts/kali_bootstrap.sh /opt/qacd
#
# Installs the service, a systemd unit and a data dir. It does NOT write your
# model key: put OLLAMA_API_KEY in /opt/qacd/.env yourself.
set -euo pipefail

PREFIX="${1:-/opt/qacd}"
DATA_DIR="${QACD_DATA_DIR:-/var/data}"
REPO="${QACD_REPO:-https://github.com/OneNessTORBlockchain/QACD-MCP.git}"
USER_NAME="${QACD_USER:-www-data}"

echo "== QACD bootstrap -> $PREFIX (data: $DATA_DIR)"
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip git curl nodejs

if [ ! -d "$PREFIX/.git" ]; then
  git clone "$REPO" "$PREFIX"
else
  git -C "$PREFIX" pull --ff-only
fi

python3 -m venv "$PREFIX/.venv"
"$PREFIX/.venv/bin/pip" install --upgrade pip -q
"$PREFIX/.venv/bin/pip" install -r "$PREFIX/requirements.txt" -q

mkdir -p "$DATA_DIR"
chown -R "$USER_NAME":"$USER_NAME" "$DATA_DIR" "$PREFIX"
[ -f "$PREFIX/.env" ] || install -m 600 /dev/null "$PREFIX/.env"
grep -q QACD_DATA_DIR "$PREFIX/.env" || echo "QACD_DATA_DIR=$DATA_DIR" >> "$PREFIX/.env"
grep -q OLLAMA_API_KEY "$PREFIX/.env" || echo "OLLAMA_API_KEY=" >> "$PREFIX/.env"

cat > /etc/systemd/system/qacd.service <<UNIT
[Unit]
Description=QACD MCP lab
After=network.target

[Service]
User=$USER_NAME
WorkingDirectory=$PREFIX
EnvironmentFile=$PREFIX/.env
ExecStart=$PREFIX/.venv/bin/python -m qacd.server
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now qacd
sleep 2
curl -fsS "http://127.0.0.1:${PORT:-8000}/health" && echo

cat <<'NEXT'

Next steps
  1. put OLLAMA_API_KEY (and MODEL_A / MODEL_B if you change them) in /opt/qacd/.env
     then: systemctl restart qacd
  2. expose it, e.g. Caddy:
        mcp.qaclab.fun { reverse_proxy 127.0.0.1:8000 }
     or nginx with proxy_buffering off + proxy_read_timeout 3600s
  3. register the client:
        claude mcp add --transport http qacd https://mcp.qaclab.fun/mcp
  4. verify: curl -s https://mcp.qaclab.fun/health
NEXT
