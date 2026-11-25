#!/bin/sh
# perf_sample.sh — 管线运行期间的 NAS 资源快照（低冲击）
#
# 为什么要它
#   之前只能拿"同码同数据的本机实测 + 耗时比"去推算 NAS 峰值，属间接证据。
#   这里在宿主上直接采，拿到的是真值。
#
# 为什么要控冲击（三条硬约束）
#   1. /proc 读取是内核内存映射，开销微秒级 → 每 15s 一次，不构成负担
#   2. `docker stats --no-stream` 要访问 daemon 并做两次 cgroup 采样，
#      单次约 0.5~2s CPU → **每 60s 才采一次**，绝不同频
#   3. 不装任何常驻服务、不写系统目录；脚本随管线启动、随管线退出，
#      并自带 MAX 秒上限（管线异常挂掉时也不会残留）
#
# 用法
#   sh perf_sample.sh <输出CSV> [最长秒数，默认1500]
#
# 输出列
#   ts,load1,load5,cpu_pct,mem_avail_mb,mem_total_mb,
#   ctr_cpu_pct,ctr_mem_pct,ctr_mem_mb,vol_avail_mb

CSV="$1"
MAX="${2:-1500}"
if [ -z "$CSV" ]; then
  echo "用法: perf_sample.sh <csv路径> [最长秒数]" >&2
  exit 2
fi

mkdir -p "$(dirname "$CSV")" 2>/dev/null
if [ ! -f "$CSV" ]; then
  echo "ts,load1,load5,cpu_pct,mem_avail_mb,mem_total_mb,ctr_cpu_pct,ctr_mem_pct,ctr_mem_mb,vol_avail_mb" > "$CSV"
fi

DOCKER=/usr/local/bin/docker
INTERVAL=15
CTR_EVERY=4          # 每 4 个 15s = 60s 采一次容器指标
ROUNDS=$((MAX / INTERVAL))

# 整机 CPU 初值（/proc/stat 第一行：user nice system idle iowait irq softirq steal）
set -- $(awk '/^cpu /{print $2+$3+$4+$5+$6+$7+$8, $5}' /proc/stat 2>/dev/null)
PREV_TOT=${1:-0}
PREV_IDLE=${2:-0}

i=0
while [ "$i" -lt "$ROUNDS" ]; do
  sleep "$INTERVAL"

  for f in /proc/stat /proc/loadavg /proc/meminfo; do
    [ -r "$f" ] || exit 0
  done

  # ---- 整机 ----
  set -- $(awk '/^cpu /{print $2+$3+$4+$5+$6+$7+$8, $5}' /proc/stat 2>/dev/null)
  TOT=${1:-$PREV_TOT}; IDLE=${2:-$PREV_IDLE}
  DTOT=$((TOT - PREV_TOT)); DIDLE=$((IDLE - PREV_IDLE))
  [ "$DTOT" -gt 0 ] || DTOT=1
  [ "$DIDLE" -gt 0 ] || DIDLE=0
  CPU=$(( 100 * (DTOT - DIDLE) / DTOT ))
  PREV_TOT=$TOT; PREV_IDLE=$IDLE

  LOAD=$(awk '{print $1" "$2}' /proc/loadavg 2>/dev/null)
  L1=$(echo "$LOAD" | cut -d' ' -f1)
  L5=$(echo "$LOAD" | cut -d' ' -f2)

  # MemAvailable 是 kernel 3.14+ 才有；缺失时退回 Free+Buffers+Cached（近似值）
  MEM=$(
    awk '/^MemTotal:/{t=$2} /^MemAvailable:/{a=$2} /^MemFree:/{f=$2}
         /^Buffers:/{b=$2} /^Cached:/{c=$2}
         END{ if (a == "") a = f + b + c; printf "%d %d", a/1024, t/1024 }' \
        /proc/meminfo 2>/dev/null
  )
  MEMA=$(echo "$MEM" | cut -d' ' -f1)
  MEMT=$(echo "$MEM" | cut -d' ' -f2)

  # ---- 卷剩余（每次一起采，df 只读 superblock，开销可忽略）----
  VOL=$(df -m /volume1 2>/dev/null | awk 'NR==2{print $4}')

  # ---- 容器（每 60s 一次）----
  # 只认 sunglows 镜像跑出来的容器：NAS 上可能同时有别的容器，取「第一行」会张冠李戴。
  # ★ 2026-10-19 修：`docker run` 不给 --name 时容器名是随机词（如 vigilant_bardeen），
  #   按名字 grep "sunglows" **永远匹配不到** → 首次采样 76 行全是 0（静默失效）。
  #   改为先用 `docker ps --filter ancestor=<镜像>` 取容器 ID，再对 ID 做 stats。
  #   拿不到（本轮容器已退出）就记 0，由 perf_report 当缺采跳过，
  #   绝不把别的容器的数字写进我们自己的账本。
  CTR_CPU=0; CTR_MEMP=0; CTR_MEM=0
  if [ $((i % CTR_EVERY)) -eq 0 ] && [ -x "$DOCKER" ]; then
    CID=$("$DOCKER" ps --filter ancestor=sunglows-pipeline --format '{{.ID}}' 2>/dev/null | head -1)
    if [ -n "$CID" ]; then
      LINE=$("$DOCKER" stats --no-stream --format '{{.Name}}|{{.CPUPerc}}|{{.MemPerc}}|{{.MemUsage}}' "$CID" 2>/dev/null | head -1)
    else
      LINE=""
    fi
    if [ -n "$LINE" ]; then
      CTR_CPU=$(echo "$LINE" | cut -d'|' -f2 | tr -d '% ')
      CTR_MEMP=$(echo "$LINE" | cut -d'|' -f3 | tr -d '% ')
      RAWMEM=$(echo "$LINE" | cut -d'|' -f4 | awk '{print $1}')
      case "$RAWMEM" in
        *GiB) CTR_MEM=$(echo "$RAWMEM" | sed 's/GiB//' | awk '{printf "%.0f", $1*1024}') ;;
        *MiB) CTR_MEM=$(echo "$RAWMEM" | sed 's/MiB//' | awk '{printf "%.0f", $1}') ;;
        *KiB) CTR_MEM=$(echo "$RAWMEM" | sed 's/KiB//' | awk '{printf "%.0f", $1/1024}') ;;
        *)    CTR_MEM=0 ;;
      esac
    fi
  fi

  printf '%s,%s,%s,%s,%s,%s,%s,%s,%s,%s\n' \
    "$(date '+%F %H:%M:%S')" "${L1:-0}" "${L5:-0}" "$CPU" \
    "${MEMA:-0}" "${MEMT:-0}" "${CTR_CPU:-0}" "${CTR_MEMP:-0}" "${CTR_MEM:-0}" "${VOL:-0}" \
    >> "$CSV"

  i=$((i + 1))
done
exit 0
