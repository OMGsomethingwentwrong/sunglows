"""GFS 0.25° 下载（NOMADS filter 通道，免 key）。

只抓中国区域子集 + 必要变量，单文件从几百 MB 压到几 MB。
用法：python pipeline/download_gfs.py [--cycle YYYYMMDDHH]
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

G = CFG["gfs"]
R = CFG["region"]
RAW = ROOT / CFG["paths"]["raw"] / "gfs"


def latest_cycle(max_age_hours: int = 12) -> str:
    """探测最新可用的 GFS cycle（YYYYMMDDHH），从当前 UTC 往回找。

    2026-09-22 修订：每个时次最多 3 次重试（瞬时网络抖动曾致整源失败一轮）。
    """
    now = datetime.now(timezone.utc)
    for h in range(0, max_age_hours + 6, 6):
        t = now - timedelta(hours=h)
        cycle = t.replace(hour=(t.hour // 6) * 6, minute=0, second=0, microsecond=0)
        date, hh = cycle.strftime("%Y%m%d"), cycle.strftime("%H")
        url = (f"{G['base_url']}?dir=%2Fgfs.{date}%2F{hh}%2Fatmos"
               f"&file=gfs.t{hh}z.pgrb2.{G['resolution']}.f000"
               f"&lev_entire_atmosphere=on&var_TCDC=on")
        for attempt in (1, 2, 3):
            try:
                r = requests.head(url, timeout=15)
                if r.status_code == 200:
                    return f"{date}{hh}"
                break  # 404 等确定性失败不重试
            except requests.RequestException as e:
                print(f"  [probe] gfs {date} {hh}z: {type(e).__name__} (try {attempt})",
                      flush=True)
                time.sleep(5 * attempt)
    raise RuntimeError("近 12 小时内无可用 GFS cycle，NOMADS 可能挂了")


def download_one(cycle: str, fhour: int, retries: int = 3) -> Path | None:
    date, hh = cycle[:8], cycle[8:]
    f = f"f{fhour:03d}"
    params = {
        "dir": f"/gfs.{date}/{hh}/atmos",
        "file": f"gfs.t{hh}z.pgrb2.{G['resolution']}.{f}",
        "subregion": "",
        "leftlon": R["leftlon"], "rightlon": R["rightlon"],
        "toplat": R["toplat"], "bottomlat": R["bottomlat"],
    }
    for lev in G["levels"]:
        params[f"lev_{lev}"] = "on"
    for var in G["variables"]:
        params[f"var_{var}"] = "on"

    out = RAW / f"gfs_{cycle}_{f}.grib2"
    if out.exists() and out.stat().st_size > 1000:
        return out  # 幂等：已下过的跳过

    for attempt in range(1, retries + 1):
        try:
            with requests.get(G["base_url"], params=params, stream=True, timeout=120) as r:
                if r.status_code != 200:
                    raise RuntimeError(f"HTTP {r.status_code}")
                tmp = out.with_suffix(".tmp")
                with open(tmp, "wb") as fp:
                    for chunk in r.iter_content(1 << 20):
                        fp.write(chunk)
                tmp.rename(out)
            return out
        except Exception as e:
            print(f"  [retry {attempt}/{retries}] {f}: {e}", flush=True)
            time.sleep(5 * attempt)
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cycle", help="YYYYMMDDHH，缺省自动探测最新")
    args = ap.parse_args()

    RAW.mkdir(parents=True, exist_ok=True)
    cycle = args.cycle or latest_cycle()
    print(f"[GFS] cycle = {cycle}", flush=True)

    ok, fail = 0, []
    for fh in G["forecast_hours"]:
        p = download_one(cycle, fh)
        if p:
            ok += 1
            print(f"  ok  f{fh:03d}  {p.stat().st_size/1e6:.1f} MB", flush=True)
        else:
            fail.append(fh)
            print(f"  FAIL f{fh:03d}", flush=True)

    print(f"[GFS] done: {ok} ok, {len(fail)} failed {fail}", flush=True)
    return 0 if not fail else 1


if __name__ == "__main__":
    sys.exit(main())
