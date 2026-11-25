"""ECMWF IFS open data 0.25° 下载（AWS Open Data 镜像，免 key，CC-BY-4.0 须署名）。

为什么走 AWS 镜像而不是官方 data.ecmwf.int：
官方站整文件 ~137MB/step 且无 .index；AWS 镜像每个 grib2 旁边有 .index
记录各变量的字节偏移，用 HTTP Range 只拉 tcc/tcwv，单 step 压到 ~1MB。

注意：EC open data 云量只有 tcc（无 lcc/mcc/hcc/云底高），分层云量由 GFS 提供。

用法：python pipeline/download_ec.py [--date YYYYMMDD --cycle HH]
"""
import argparse
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
CFG = yaml.safe_load((ROOT / "pipeline" / "config.yaml").read_text(encoding="utf-8"))

E = CFG["ecmwf"]
RAW = ROOT / CFG["paths"]["raw"] / "ecmwf"
WANTED = set(E["params"])  # {"lcc","mcc","hcc"}

# 双通道（2026-09-29）：主=官方站，备=AWS 镜像
BASES = [E["base_url"]] + ([E["fallback_url"]] if E.get("fallback_url") else [])
HOST = {E["base_url"]: "official", E.get("fallback_url", ""): "s3"}


def latest_run() -> tuple[str, str]:
    """返回 (date, cycle)。00/12 为 oper 全时效，06/18 为 scda 短预报。

    2026-09-29 双通道：主=官方 data.ecmwf.int，备=AWS S3 镜像（慢性 503）。
    每个候选时次先试主通道，再试备用；503 退避重试逻辑不变。
    """
    now = datetime.now(timezone.utc)
    for h in range(0, 30, 6):
        t = now - timedelta(hours=h)
        cycle_h = (t.hour // 6) * 6
        t = t.replace(hour=cycle_h, minute=0, second=0, microsecond=0)
        date, hh = t.strftime("%Y%m%d"), t.strftime("%H")
        stream = "oper" if hh in ("00", "12") else "scda"
        path = (f"/{date}/{hh}z/{E['model']}/{E['resolution']}"
                f"/{stream}/{date}{hh}0000-0h-{stream}-fc.index")
        for base in BASES:
            for attempt in (1, 2, 3):
                try:
                    r = requests.get(base + path, timeout=15)
                    ok = r.status_code == 200 and len(r.content) > 100
                    print(f"  [probe] {HOST[base]} {date} {hh}z {stream}: "
                          f"HTTP {r.status_code} {len(r.content)}B (try {attempt})", flush=True)
                    if ok:
                        return date, hh
                    if r.status_code == 404:
                        break  # 404=时次未上架，确定性失败不重试，换通道/时次
                    if r.status_code >= 500 or r.status_code == 429:
                        # S3=503 SlowDown，官方站=429 公平限流，均退避重试
                        time.sleep(8 * attempt)
                        continue
                    break
                except requests.RequestException as e:
                    print(f"  [probe] {HOST[base]} {date} {hh}z {stream}: "
                          f"{type(e).__name__} {str(e)[:100]} (try {attempt})", flush=True)
                    time.sleep(5 * attempt)
    raise RuntimeError("近 30 小时内无可用 ECMWF open data 时次")


def fetch_index(url: str) -> list[tuple[int, int]]:
    """解析 .index，返回目标变量的 (offset, length) 列表。5xx 退避重试。"""
    r = None
    for attempt in (1, 2, 3):
        r = requests.get(url, timeout=30)
        if r.status_code < 500 and r.status_code != 429:
            break
        print(f"  [index] HTTP {r.status_code} (try {attempt})，退避重试", flush=True)
        time.sleep(10 * attempt)
    r.raise_for_status()
    ranges = []
    for line in r.text.splitlines():
        try:
            import json
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("param") in WANTED:
            ranges.append((int(rec["_offset"]), int(rec["_length"])))
    return ranges


def _download_from(stem: str, out: Path, step: int) -> Path | None:
    """从单一通道下载一个 step（index + Range 抽变量）。成功返回路径，失败抛异常。"""
    grib_url, index_url = stem + ".grib2", stem + ".index"
    ranges = fetch_index(index_url)
    if not ranges:
        if step == 0:
            print("  step 0 为分析场，无 tcc/tcwv，跳过", flush=True)
            return out if out.exists() else None
        raise RuntimeError("index 中无目标变量")
    tmp = out.with_suffix(".tmp")
    with open(tmp, "wb") as fp:
        for off, length in ranges:
            for r_attempt in (1, 2, 3):
                r = requests.get(grib_url, headers={"Range": f"bytes={off}-{off+length-1}"}, timeout=120)
                if r.status_code < 500 and r.status_code != 429:
                    break
                print(f"  [range] HTTP {r.status_code} (try {r_attempt})，退避", flush=True)
                time.sleep(8 * r_attempt)
            r.raise_for_status()
            fp.write(r.content)
            time.sleep(1)  # 礼貌间隔，降低 SlowDown 概率
    tmp.rename(out)
    return out


def download_step(date: str, hh: str, step: int, retries: int = 3) -> Path | None:
    stream = "oper" if hh in ("00", "12") else "scda"
    path = (f"/{date}/{hh}z/{E['model']}/{E['resolution']}"
            f"/{stream}/{date}{hh}0000-{step}h-{stream}-fc")
    out = RAW / f"ec_{date}{hh}_s{step:03d}.grib2"
    if out.exists() and out.stat().st_size > 1000:
        return out

    for attempt in range(1, retries + 1):
        for base in BASES:
            try:
                return _download_from(base + path, out, step)
            except Exception as e:  # noqa: BLE001
                print(f"  [retry {attempt}/{retries}] step {step} {HOST[base]}: "
                      f"{str(e)[:100]}", flush=True)
        time.sleep(10 * attempt)
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    ap.add_argument("--cycle")
    args = ap.parse_args()

    RAW.mkdir(parents=True, exist_ok=True)
    if args.date and args.cycle:
        date, hh = args.date, args.cycle
    else:
        date, hh = latest_run()
    print(f"[EC] run = {date} {hh}z", flush=True)

    ok, fail = 0, []
    for step in E["steps"]:
        p = download_step(date, hh, step)
        if p:
            ok += 1
            print(f"  ok  s{step:03d}  {p.stat().st_size/1e6:.1f} MB", flush=True)
        else:
            fail.append(step)
            print(f"  FAIL s{step:03d}", flush=True)

    print(f"[EC] done: {ok} ok, {len(fail)} failed {fail}", flush=True)
    # 2026-09-29 策略放宽（方案 B）：≥15/17 即算成功——缺的场多在夜间空窗，
    # 不影响朝晚事件计算，且下轮幂等自动补齐。
    return 0 if ok >= 15 else 1


if __name__ == "__main__":
    sys.exit(main())
