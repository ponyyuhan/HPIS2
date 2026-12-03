#!/usr/bin/env bash
# Two demo pages from one checkout, each its own process (so a run on one never stops the other):
#
#   port 1  hpis2-demo        HPIS_DEMO_PORT (as installed, normally 8780; recording https 8781)
#           多端协同 without 先同步到手机: 单设备直传 next to HPIC 2.0, without 场景 numbers or 「HPIC 1.0」
#           labels, and in it both lanes' models answer on their own: a neutral prompt (no 「PC 邮件：…」
#           format, nothing about devices a lane did not get), shown as written.
#           单端问答 offers 会议总结1/2 and 德国出差1/2 (config.SINGLE)
#   port 2  hpis2-demo-full   HPIS_DEMO_FULL_PORT [8782]; recording https on the next port [8783]
#           多端协同 with 场景一、二、三 and the 单端问答 questions as before
#
# Run after install_services.sh (it calls this at the end) or on its own after a `git pull`:
#   ./two_ports.sh
# It reuses hpis2-demo's unit and model settings (~/.config/hpis2/demo.env); each page's own settings
# go to a file read after that one (systemd lets a later EnvironmentFile override an earlier one).
# Port 2 keeps its HPIS store in a runtime folder of its own; its first start encrypts the data once
# (a few minutes, the page shows progress).
set -euo pipefail

units=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
conf=${XDG_CONFIG_HOME:-$HOME/.config}/hpis2
base=$units/hpis2-demo.service
if [[ ! -f $base ]]; then
  echo "hpis2-demo.service is not installed yet: run ./install_services.sh first." >&2
  exit 1
fi
port2=${HPIS_DEMO_FULL_PORT:-8782}
https2=${HPIS_DEMO_FULL_HTTPS_PORT:-$((port2 + 1))}
runtime1=$(sed -n 's/^HPIS_DEMO_RUNTIME="\{0,1\}\([^"]*\)"\{0,1\}$/\1/p' "$conf/demo.env" 2>/dev/null | tail -n1)
runtime2=${HPIS_DEMO_FULL_RUNTIME:-${runtime1:+$runtime1-full}}
runtime2=${runtime2:-${XDG_CACHE_HOME:-$HOME/.cache}/hpis2-demo-full}
mkdir -p "$conf" "$units/hpis2-demo.service.d"

# Port 1: 多端协同 with 单设备直传 only, the models answering on their own there.
{
  echo "# Written by two_ports.sh: the page on hpis2-demo's port: 多端协同 without 先同步到手机;"
  echo "# in 单设备直传 both lanes ask with a neutral prompt and the answers are shown as written."
  echo "HPIS_DEMO_SCENARIOS=direct"
  echo "HPIS_DEMO_NATURAL=direct"
} > "$conf/demo-port1.env"
printf '[Service]\nEnvironmentFile=%s\n' "$conf/demo-port1.env" > "$units/hpis2-demo.service.d/port1.conf"

# Port 2: the full page as before, with its own https port and runtime folder.
{
  echo "# Written by two_ports.sh: the full page on port $port2."
  echo "HPIS_DEMO_SCENARIOS=sync,direct"
  echo "HPIS_DEMO_NATURAL="
  echo "HPIS_DEMO_SINGLE=minutes,checkup,card,trip,school,photo_germany,photo_korea,photo_seoul_night,photo_sakura,sport_month,sport_halfmarathon,sport_sleep,car_month,car_charging"
  echo "HPIS_DEMO_HTTPS_PORT=$https2"
  echo "HPIS_DEMO_RUNTIME=$runtime2"
} > "$conf/demo-full.env"
awk -v port="$port2" -v extra="$conf/demo-full.env" '
  /^Description=/ { print "Description=HPIS 2.0 demo, full page on port " port; next }
  /^ExecStart=/   { sub(/--port [0-9]+/, "--port " port); print; next }
  /^EnvironmentFile=/ { print; print "EnvironmentFile=" extra; next }
  { print }
' "$base" > "$units/hpis2-demo-full.service"

systemctl --user daemon-reload
systemctl --user enable hpis2-demo-full.service >/dev/null
systemctl --user restart hpis2-demo.service hpis2-demo-full.service

host_ip=$(hostname -I 2>/dev/null | awk '{print $1}')
port1=$(sed -n 's/^ExecStart=.*--port \([0-9]*\).*/\1/p' "$base")
echo "page 1 (单设备直传 only, models answering on their own): http://${host_ip:-<server>}:${port1:-8780}"
echo "page 2 (the full page as before):                     http://${host_ip:-<server>}:$port2   (recording: https://${host_ip:-<server>}:$https2)"
echo "page 2 keeps its data in $runtime2; its first start takes a few minutes."
echo "status: systemctl --user status hpis2-demo hpis2-demo-full"
echo "logs:   journalctl --user -u hpis2-demo-full -f"
