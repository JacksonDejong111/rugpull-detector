#!/usr/bin/env bash
# One-time setup on a fresh Ubuntu 22.04/24.04 droplet. Run as root from the
# unzipped pumpscan folder:  bash deploy/setup.sh
set -e
apt-get update -y
apt-get install -y python3 python3-venv python3-pip
id -u pumpscan >/dev/null 2>&1 || useradd -r -m -s /usr/sbin/nologin pumpscan
mkdir -p /opt/pumpscan
cp -r . /opt/pumpscan/
cd /opt/pumpscan
[ -f .env ] || cp deploy/env.example .env
python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt scikit-learn numpy
mkdir -p data
chown -R pumpscan:pumpscan /opt/pumpscan
cp deploy/pumpscan.service /etc/systemd/system/pumpscan.service
systemctl daemon-reload
systemctl enable pumpscan
echo
echo "Now edit /opt/pumpscan/.env (nano /opt/pumpscan/.env), then:"
echo "  systemctl start pumpscan"
echo "  tail -f /opt/pumpscan/watch.log"
