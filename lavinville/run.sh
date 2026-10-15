#!/usr/bin/env bash
# Lavinville — one-button start.
# Ensures the LavinMQ broker is up, then starts the all-in-one central server.
# Everything (dashboard, patrol, 112, join, phones, simulated world) runs from
# central.py on port 8000. Skiers join from their phones via the QR on the dashboard.
set -e
cd "$(dirname "$0")"

# Repo layout: lavinville/ is two levels under the LavinMQ root that has start.sh.
BROKER_ROOT="$(cd ../.. && pwd)"
VENV_PY="${VENV_PY:-$BROKER_ROOT/.venv/bin/python}"

# 1. Start the broker if it isn't already answering.
if ! curl -sf -u guest:guest http://127.0.0.1:15672/api/overview >/dev/null 2>&1; then
  echo "Starting LavinMQ broker..."
  "$BROKER_ROOT/start.sh"
else
  echo "LavinMQ broker already running."
fi

# 2. Make sure deps are present (quiet, quick no-op if already installed).
"$VENV_PY" -m pip install -q -r requirements.txt

# 3. Start the all-in-one server.
IP=$("$VENV_PY" -c "import mqttutil as m; print(m.lan_ip())")
echo
echo "Lavinville is starting."
echo "  Dashboard:  http://localhost:8000"
echo "  Join (phone, same wifi):  http://$IP:8000/join"
echo
exec "$VENV_PY" central.py
