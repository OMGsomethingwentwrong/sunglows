#!/bin/sh
# SUNGLOWS sunsetbot 地图归档轮次
SUNGLOWS_ROOT="${SUNGLOWS_ROOT:-/volume1/sunglows}"
ROOT="$SUNGLOWS_ROOT"

LOG=$ROOT/logs/docker_maps_$(date +%Y%m%d).log
echo "[$(date '+%F %T')] maps start" >> "$LOG"
/usr/local/bin/docker run --rm --memory=1g \
  --user 1026:100 --group-add 101 -e HOME=/home/app \
  -v $ROOT:/workspace \
  sunglows-pipeline python pipeline/sunsetbot_maps.py >> "$LOG" 2>&1
rc=$?
echo "[$(date '+%F %T')] maps end rc=$rc" >> "$LOG"
find $ROOT/logs -name 'docker_maps_*.log' -mtime +30 -delete 2>/dev/null
# --- wecom push (2026-09-20 Task#23): 09:20/16:40/21:20 BJT 轮后播报 ---
H=$(TZ=Asia/Shanghai date +%H)
case "$H" in
  09) SLOT=noon ;;
  16) SLOT=evening ;;
  21) SLOT=night ;;
  *)  SLOT= ;;
esac
if [ -n "$SLOT" ]; then
  echo "[$(date '+%F %T')] wecom push slot=$SLOT" >> "$LOG"
  /usr/local/bin/docker run --rm --memory=1g \
    --user 1026:100 --group-add 101 -e HOME=/home/app \
    -v $ROOT:/workspace -w /workspace \
    sunglows-pipeline python tools/wecom_push.py --slot "$SLOT" >> "$LOG" 2>&1 || true
fi
# --- sunsetbot collect (2026-09-22 M2-0): 09:20/21:20 轮后采集对照数据 ---
case "$H" in
  09|21)
    echo "[$(date '+%F %T')] sunsetbot collect slot=$SLOT" >> "$LOG"
    /usr/local/bin/docker run --rm --memory=1g \
      --user 1026:100 --group-add 101 -e HOME=/home/app \
      -v $ROOT:/workspace -w /workspace \
      sunglows-pipeline python pipeline/sunsetbot_collect.py --slot "$SLOT" >> "$LOG" 2>&1 || true
    ;;
esac
exit $rc
