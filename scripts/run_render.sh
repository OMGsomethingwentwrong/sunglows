#!/bin/sh
# SUNGLOWS 全国鲜艳度图 · 每日轮（DSM 计划任务以 root 调用；容器内以 1026 身份写文件）
# 产出：$ROOT/data/maps/<日期>/  8 组 × 4 格式；末尾推企微
SUNGLOWS_ROOT="${SUNGLOWS_ROOT:-/volume1/sunglows}"
ROOT="$SUNGLOWS_ROOT"

LOG=$ROOT/logs/docker_render_$(date +%Y%m%d).log
echo "[$(date '+%F %T')] render start" >> "$LOG"

/usr/local/bin/docker run --rm --memory=2g \
  --user 1026:100 --group-add 101 -e HOME=/home/app \
  -v $ROOT:/workspace -w /workspace \
  sunglows-pipeline python pipeline/render_round.py --push >> "$LOG" 2>&1

rc=$?
echo "[$(date '+%F %T')] render end rc=$rc" >> "$LOG"

# 图保留 30 天（单日约 1.3MB，月均 40MB）
find $ROOT/data/maps -mindepth 1 -maxdepth 1 -type d -mtime +30 \
  -exec rm -rf {} + 2>/dev/null
find $ROOT/logs -name 'docker_render_*.log' -mtime +30 -delete 2>/dev/null
exit $rc
