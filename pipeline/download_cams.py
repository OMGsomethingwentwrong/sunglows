"""CAMS 全球大气成分预报下载（ADS，需 token，Copernicus 署名）。

token 配置在 %USERPROFILE%\.cdsapirc，不在本文件、不进版本库。
抓 AOD 550nm，0.4°，中国区域（area = N,W,S,E）。

用法：python pipeline/download_cams.py [--date YYYY-MM-DD --time 00|12]
"""
import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cdsapi
import yaml

ROOT = Path(__file__).resolve().parent.parent
CFG = yaml.safe_load((ROOT / "pipeline" / "config.yaml").read_text(encoding="utf-8"))

C = CFG["cams"]
R = CFG["region"]
RAW = ROOT / CFG["paths"]["raw"] / "cams"


def latest_run() -> tuple[str, str]:
    """CAMS 每日 00/12 两次，12 UTC 的通常在傍晚才发布，保守取上一时次。"""
    now = datetime.now(timezone.utc)
    # 00Z 产品约当日 08 UTC 后可得；12Z 约当日 20 UTC 后可得
    if now.hour >= 20:
        return now.strftime("%Y-%m-%d"), "12"
    if now.hour >= 8:
        return now.strftime("%Y-%m-%d"), "00"
    y = now - timedelta(days=1)
    return y.strftime("%Y-%m-%d"), "12"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD")
    ap.add_argument("--time", choices=["00", "12"])
    args = ap.parse_args()

    RAW.mkdir(parents=True, exist_ok=True)
    date, hh = (args.date, args.time) if (args.date and args.time) else latest_run()
    out = RAW / f"cams_{date.replace('-','')}{hh}_aod.grib"
    if out.exists() and out.stat().st_size > 1000:
        print(f"[CAMS] 已存在，跳过: {out}", flush=True)
        return 0

    print(f"[CAMS] run = {date} {hh}z", flush=True)
    client = cdsapi.Client()  # 自动读 ~/.cdsapirc
    client.retrieve(
        C["dataset"],
        {
            "variable": C["variables"],
            "date": date,
            "time": f"{hh}:00",
            "leadtime_hour": [str(h) for h in range(0, 49, 3)],
            "type": "forecast",
            "format": "grib",
            # area = North, West, South, East
            "area": [R["toplat"], R["leftlon"], R["bottomlat"], R["rightlon"]],
        },
        str(out),
    )
    print(f"[CAMS] ok  {out.stat().st_size/1e6:.1f} MB -> {out}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
