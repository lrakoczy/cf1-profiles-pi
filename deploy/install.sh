#!/bin/sh
# Installs or updates CF1 Profiles on the Pi. Run on the Pi from the copied pi/ folder:
#   sudo sh deploy/install.sh
# Code goes to /opt/cf1-profiles (with its own venv); profiles stay in /var/lib/cf1-profiles/state.json.
set -eu
SRC=$(cd "$(dirname "$0")/.." && pwd)
DEST=/opt/cf1-profiles
SERVICE_USER=${SERVICE_USER:-lukasz}

install -d -o "$SERVICE_USER" -g "$SERVICE_USER" "$DEST"
cp -R "$SRC/cf1pi" "$SRC/requirements.txt" "$DEST/"
chown -R "$SERVICE_USER:$SERVICE_USER" "$DEST"
if [ ! -x "$DEST/.venv/bin/python" ]; then
    sudo -u "$SERVICE_USER" python3 -m venv "$DEST/.venv"
fi
sudo -u "$SERVICE_USER" "$DEST/.venv/bin/pip" install -q -r "$DEST/requirements.txt"

sed "s/^User=.*/User=$SERVICE_USER/; s/^Group=.*/Group=$SERVICE_USER/" \
    "$SRC/deploy/cf1-profiles.service" > /etc/systemd/system/cf1-profiles.service
systemctl daemon-reload
systemctl enable cf1-profiles.service >/dev/null
systemctl restart cf1-profiles.service
echo "CF1 Profiles running: http://$(hostname).local:8080"
