#!/bin/sh
# SUNGLOWS 管线轮次（DSM 任务计划以 root 调用；容器内以 1026 身份写文件）
SUNGLOWS_ROOT="${SUNGLOWS_ROOT:-/volume1/sunglows}"
ROOT="$SUNGLOWS_ROOT"

LOG=$ROOT/logs/docker_pipeline_$(date +%Y%m%d).log
echo "[$(date '+%F %T')] round start" >> "$LOG"
# ---- 资源采样（2026-10-19）：随整轮启停，最长 1800s，脚本自带上限兜底 ----
# 只读 /proc（每 15s，微秒级）+ docker stats（每 60s，单次 0.5~2s）
# 不装常驻服务；管线异常退出时由 MAX 秒上限自行结束，不会残留
PERF_CSV="$ROOT/logs/perf_$(date +%Y%m%d).csv"
PERF_PID=""
if [ -f $ROOT/scripts/perf_sample.sh ]; then
  sh $ROOT/scripts/perf_sample.sh "$PERF_CSV" 1800 >/dev/null 2>&1 &
  PERF_PID=$!
fi
/usr/local/bin/docker run --rm --memory=2g \
  --user 1026:100 --group-add 101 -e HOME=/home/app \
  -v $ROOT:/workspace \
  -v $ROOT/secrets/.cdsapirc:/home/app/.cdsapirc:ro \
  sunglows-pipeline >> "$LOG" 2>&1
rc=$?
echo "[$(date '+%F %T')] round end rc=$rc" >> "$LOG"
# ★ 2026-11-13：rc=75 表示「上一轮仍持有锁，本轮跳过」。
#   这种情况绝不能接着渲染/推送——上一轮的数据还没更新完，renders 出去就是旧数据。
if [ "$rc" = "75" ]; then
  echo "[$(date '+%F %T')] 上一轮仍在运行，跳过归档/渲染/推送" >> "$LOG"
  exit 0
fi
find $ROOT/logs -name 'docker_pipeline_*.log' -mtime +30 -delete 2>/dev/null
# --- wecom push (2026-09-20 Task#23): 03:00 BJT 轮后推早间播报 ---
# --- 2026-09-22 v2: 非 03 轮执行异常即时条评估（4h 去重） ---
H=$(TZ=Asia/Shanghai date +%H)
case "$H" in
  03) SLOT=morning ;;
  *)  SLOT= ;;
esac
if [ -n "$SLOT" ]; then
  echo "[$(date '+%F %T')] wecom push slot=$SLOT" >> "$LOG"
  /usr/local/bin/docker run --rm --memory=1g \
    --user 1026:100 --group-add 101 -e HOME=/home/app \
    -v $ROOT:/workspace -w /workspace \
    sunglows-pipeline python tools/wecom_push.py --slot "$SLOT" >> "$LOG" 2>&1 || true
else
  echo "[$(date '+%F %T')] wecom alerts-only" >> "$LOG"
  /usr/local/bin/docker run --rm --memory=1g \
    --user 1026:100 --group-add 101 -e HOME=/home/app \
    -v $ROOT:/workspace -w /workspace \
    sunglows-pipeline python tools/wecom_push.py --alerts-only >> "$LOG" 2>&1 || true
fi
# --- 全国鲜艳度图（2026-10-18 G4）：上午 + 下午各一轮，出图后推企微 ---
# ★ 2026-10-19 修：实测管线轮次是 03:00 / 09:00 / **15:30** / 21:00（日志连续三天核实），
#   旧写法 `H="16"` 从来命中不了 → **下午图从上线起一次都没出过**，只有 09 点那一张。
#   改为：09 点出上午图；15/16 点出下午图，但当天 12:00 后已出满 8 张就跳过（防重复推送）。
#   21 点轮不补图，避免晚上打扰；`find -newermt` 不可用时 FRESH=0 → 照常出图（宁可多出）
TODAY=$(TZ=Asia/Shanghai date +%F)
DO_RENDER=0
DO_ARCHIVE=0
# ★ 2026-11-13 拍板：4 个数据窗口各出各的图、各推各的一次。
#   原来只有 09 / 15(16) 两轮出图，03 和 21 轮只推文字播报 → 一天只有 2 张图。
#   改成 4 轮全出：每个 cycle 有新的就用新的，出图后立即推送，不攒、不改口、不合并。
case "$H" in
  03|09|21) DO_RENDER=1 ;;
  15|16)
    DO_RENDER=1
    # 方案 B（2026-10-19 拍板）：只在这一轮归档三源全量因子，约 25 MB/日 ≈ 9 GB/年
    DO_ARCHIVE=1 ;;
esac
if [ "$DO_RENDER" = "1" ]; then
  RENDER_ARGS=""
  if [ "$DO_ARCHIVE" = "1" ]; then
    # 目录由 root 预建再交给容器 uid，避免 1026 首次写入被 ACL 挡。
    # 用 -R：种子/历史文件若由 SMB 账户写入，属主不同 → 将来「大小变了要覆盖」
    # 时容器会 PermissionError。递归改属主一次到位，代价 <1s。
    mkdir -p $ROOT/data/factor_archive 2>/dev/null
    chown -R 1026:100 $ROOT/data/factor_archive 2>/dev/null || true
    RENDER_ARGS="--archive-factors"
    echo "[$(date '+%F %T')] 方案B：本轮归档三源全量因子" >> "$LOG"
  fi
  echo "[$(date '+%F %T')] daily render start" >> "$LOG"
  /usr/local/bin/docker run --rm --memory=2g \
    --user 1026:100 --group-add 101 -e HOME=/home/app \
    -v $ROOT:/workspace -w /workspace \
    sunglows-pipeline python pipeline/render_round.py --push $RENDER_ARGS >> "$LOG" 2>&1 || true
  echo "[$(date '+%F %T')] daily render end" >> "$LOG"
fi

# ---- 收尾：停采样、清格点缓存（保留 3 天）----
if [ -n "$PERF_PID" ]; then
  kill "$PERF_PID" 2>/dev/null
  wait "$PERF_PID" 2>/dev/null
  chown 1026:100 "$PERF_CSV" 2>/dev/null
fi
# extract_grid 是可重建缓存（grib->npz），删了下次出图自动重算，代价约 46 秒
# maps（成品归档）与 compare.db（SSB 真值账本）永久保留，不在此清理
find $ROOT/data/extract_grid -name '*.npz' -mtime +3 -delete 2>/dev/null
# raw 原始 GRIB 保留 7 天（2026-10-29 新增）：预报时效从 48h 扩到 120h 后，
# 每轮约 41 个时次、~90 MB，一天 4 轮 ≈ 360 MB —— 不清理一年会到 130 GB。
# 7 天足够覆盖任何重抽需求（extract_grid 只留 3 天，raw 是它的上游）。
find $ROOT/data/raw -name '*.grib2' -mtime +7 -delete 2>/dev/null
find $ROOT/data/raw -name '*.idx' -mtime +7 -delete 2>/dev/null

exit $rc
