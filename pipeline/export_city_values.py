# -*- coding: utf-8 -*-
"""pipeline/export_city_values.py — 把格点结果转成「按城市查」的 JSON。

为什么要单独导出：小程序要做城市搜索，但它不可能拉全国格点（209×281×6 帧）。
370 城 × 6 帧 = 2220 个数字，JSON 约 22 KB，云数据库单文档放得下。

取值方式：城市坐标 → 最近格点 → 3×3 邻域有效均值。
用邻域而不是单点，是因为沿海城市（上海、厦门、青岛）的坐标经常落在海面格点上，
单点取到 NaN 就直接空了；3×3 能把陆地上的有效值捞回来。

输出：
    data/city_values/{date}.json
    data/city_values/latest.json   ← 同步脚本只认这个
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
GRID = ROOT / "data" / "grid_index"
OUTDIR = ROOT / "data" / "city_values"
CITIES_JS = ROOT / "zhuixia" / "miniprogram" / "utils" / "cities.js"
BJT = timezone(timedelta(hours=8))

# 与小程序 constants.js 的 FRAMES 一致
KEY_FRAMES = ["t_dawn", "t_dusk", "m_dawn", "m_dusk", "d2_dawn", "d2_dusk"]


# 独立城市表：NAS 容器里只有 data/ 和 pipeline/，**没有 zhuixia/ 目录**，
# 直接读 cities.js 会在容器里 FileNotFoundError（2026-11-18 实测）。
# 这份 JSON 由 cities.js 导出、随代码入库，两边内容保持一致。
CITIES_JSON = ROOT / "data" / "cities_370.json"


def load_cities() -> list[tuple[str, float, float]]:
    """返回 [(名称, 经度, 纬度)]。优先独立 JSON，退回读小程序源码。"""
    if CITIES_JSON.exists():
        rows = json.loads(CITIES_JSON.read_text(encoding="utf-8"))
        return [(n, float(lo), float(la)) for n, lo, la in rows]
    txt = CITIES_JS.read_text(encoding="utf-8")
    rows2 = re.findall(r'\["([^"]+)",\s*([\d.]+),\s*([\d.]+)\]', txt)
    return [(n, float(lo), float(la)) for n, lo, la in rows2]


def pick_npz(date: str, grid: Path) -> Path | None:
    """取该日期最新的一份格点快照。"""
    ymd = date.replace("-", "")
    cands = sorted(grid.glob(f"{date}_*.npz"))
    if not cands:
        cands = sorted(grid.glob(f"{date}_*{ymd}*.npz"))
    return cands[-1] if cands else None


def series_at(vivid: np.ndarray, frames: list[str], lat, lon, la, lo) -> list:
    """城市坐标 → 6 帧数值（3×3 邻域有效均值，无有效值则 None）。"""
    i = int(np.argmin(np.abs(lat - la)))
    j = int(np.argmin(np.abs(lon - lo)))
    out = []
    for key in KEY_FRAMES:
        if key not in frames:
            out.append(None)
            continue
        k = frames.index(key)
        blk = vivid[k, max(0, i - 1):i + 2, max(0, j - 1):j + 2]
        ok = np.isfinite(blk)
        out.append(round(float(blk[ok].mean()), 3) if ok.any() else None)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=datetime.now(BJT).strftime("%Y-%m-%d"))
    ap.add_argument("--cycle", default="", help="数据周期，如 00Z；留空则从文件名取")
    ap.add_argument("--grid", default=str(GRID), help="格点快照目录（默认 data/grid_index，可用 SUNGLOWS_EXTRA_DATA 指向外部目录）")
    args = ap.parse_args()

    npz = pick_npz(args.date, Path(args.grid))
    if not npz:
        print(f"[city] 找不到 {args.date} 的格点快照，跳过")
        return 0

    d = np.load(npz, allow_pickle=True)
    vivid = d["vivid"].astype(np.float32)
    lat = d["lat"].astype(np.float64)
    lon = d["lon"].astype(np.float64)
    lat = lat[:, 0] if lat.ndim == 2 else lat
    lon = lon[0, :] if lon.ndim == 2 else lon
    lat = lat.ravel()
    lon = lon.ravel()
    frames = [str(x) for x in d["frames"]]

    cycle = args.cycle
    if not cycle:
        m = re.search(r"_(\d{10})\.npz$", npz.name)
        cycle = (m.group(1)[-2:] + "Z") if m else ""

    cities = load_cities()
    table: dict[str, list] = {}
    missing = 0
    for name, lo, la in cities:
        s = series_at(vivid, frames, lat, lon, la, lo)
        if all(v is None for v in s):
            missing += 1
            continue
        table[name] = s

    payload = {
        "date": args.date,
        "cycle": cycle,
        "updated": datetime.now(BJT).isoformat(timespec="seconds"),
        "grid_deg": 0.25,
        "frames": KEY_FRAMES,
        "cities": table,
    }
    OUTDIR.mkdir(parents=True, exist_ok=True)
    txt = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    (OUTDIR / f"{args.date}.json").write_text(txt, encoding="utf-8")
    (OUTDIR / "latest.json").write_text(txt, encoding="utf-8")

    vals = [v for row in table.values() for v in row if v is not None]
    print(f"[city] {len(table)}/{len(cities)} 城有值（{missing} 城全空）"
          f"　{len(txt)/1024:.0f} KB　cycle={cycle}")
    if vals:
        print(f"[city] 数值范围 {min(vals):.3f} ~ {max(vals):.3f}"
              f"　≥0.4 的城市 {sum(1 for row in table.values() if row[1] and row[1] >= 0.4)} 个（当晚日落）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
