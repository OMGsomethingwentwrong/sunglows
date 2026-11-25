"""extract_grid.py — GRIB2 → **全格点** 161×281 网格 NPZ（G1：数据层全格点）

与现产 `extract.py` 的关系：**解码/过滤规则完全复用**（instant 场、跳过 avg_*、
气压层 icmr/r 逐层拆分、2D 的 r 归到 rh2m），唯一区别是**不再抽 40 城最近点，
而是保留整场并重采样到统一目标网格**。现产 `extract.py` 一行不动。

目标网格（与 GFS 原生子集完全一致，零重采样）：
    lat 15.00 … 55.00 step 0.25 → 161
    lon 70.00 … 140.00 step 0.25 → 281
    → 45,241 格点

各源处理：
    GFS  原生 161×281          → 直取，零重采样
    EC   全球 721×1440 @0.25   → 按 70–140E / 15–55N 切片（经度已对齐，取最近索引）
    CAMS 100×176 @0.4°（lat 15.2–54.8）→ **手写 numpy 双线性**到 0.25°

输出：data/extract_grid/{src}_{cycle}.npz
    lat(161,) lon(281,) times(T,) + 各变量 (T,161,281) float32

用法：python pipeline/extract_grid.py --cycle 2026101800 [--source gfs|ecmwf|cams]
"""
import argparse
import os
import sys
import warnings
from pathlib import Path

import cfgrib
import numpy as np
import pandas as pd
import yaml

warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parent.parent
CFG = yaml.safe_load((ROOT / "pipeline" / "config.yaml").read_text(encoding="utf-8"))

GRID_STEP = 0.25
R = CFG["region"]
GRID_LAT = np.round(np.arange(R["bottomlat"], R["toplat"] + 1e-9, GRID_STEP), 2)
GRID_LON = np.round(np.arange(R["leftlon"], R["rightlon"] + 1e-9, GRID_STEP), 2)
NLAT, NLON = len(GRID_LAT), len(GRID_LON)

GFS_VARS = {"lcc", "mcc", "hcc", "tcc", "icmr", "r", "r2", "pwat"}
EC_VARS = {"tcc", "tcwv"}
CAMS_VARS = {"aod550"}


def default_paths() -> tuple[Path, Path]:
    """原始场与格点快照目录。

    默认用项目内 data/。数据放在别处（外挂盘、网络挂载）时，
    用环境变量 SUNGLOWS_EXTRA_DATA 指向那个数据根目录即可，不写死路径。
    """
    extra = os.environ.get("SUNGLOWS_EXTRA_DATA")
    if extra:
        d = Path(extra)
        if (d / "raw").exists():
            return d / "raw", d / "extract_grid"
    d = ROOT / "data"
    return d / "raw", d / "extract_grid"


def var_key(v: str) -> str:
    return "rh2m" if v == "r2" else v


# ------------------------------------------------------------------ 重采样
def _slice_nearest(lat: np.ndarray, lon: np.ndarray, arr: np.ndarray):
    """按目标网格取最近索引（源已是 0.25° 规则网格时等价于精确切片）。"""
    lon = np.where(lon > 180, lon - 360, lon)
    o = np.argsort(lon)
    lon, arr = lon[o], arr[..., o]
    ii = np.abs(lat[:, None] - GRID_LAT[None, :]).argmin(axis=0)
    jj = np.abs(lon[:, None] - GRID_LON[None, :]).argmin(axis=0)
    return arr[..., ii, :][..., jj]


def _bilinear(lat: np.ndarray, lon: np.ndarray, arr: np.ndarray):
    """numpy 双线性（不引入 scipy）。lat 需为升序。"""
    lon = np.where(lon > 180, lon - 360, lon)
    o = np.argsort(lon)
    lon, arr = lon[o], arr[..., o]
    o2 = np.argsort(lat)
    lat, arr = lat[o2], arr[..., o2, :]

    yi = np.clip(np.searchsorted(lat, GRID_LAT) - 1, 0, len(lat) - 2)
    xi = np.clip(np.searchsorted(lon, GRID_LON) - 1, 0, len(lon) - 2)
    y0, y1 = lat[yi], lat[yi + 1]
    x0, x1 = lon[xi], lon[xi + 1]
    wy = (GRID_LAT - y0) / (y1 - y0)                      # (161,)
    wx = (GRID_LON - x0) / (x1 - x0)                      # (281,)

    a = arr[..., yi, :][..., :, xi]
    b = arr[..., yi + 1, :][..., :, xi]
    c = arr[..., yi, :][..., :, xi + 1]
    d = arr[..., yi + 1, :][..., :, xi + 1]
    # 广播形状：(161,1) / (1,281)；三维时前面补 1
    sy = (1,) * (a.ndim - 2) + (NLAT, 1)
    sx = (1,) * (a.ndim - 2) + (1, NLON)
    wy, wx = wy.reshape(sy), wx.reshape(sx)
    return ((a * (1 - wx) + c * wx) * (1 - wy)
            + (b * (1 - wx) + d * wx) * wy)


_COVER_WARNED: set = set()


def _coverage(lat, lon):
    """源网格未覆盖的目标格点 → False。防止最近邻在边界钳位、把边缘行复制一大片。"""
    lonn = np.where(lon > 180.0, lon - 360.0, lon)
    dlat = float(np.median(np.abs(np.diff(lat)))) if len(lat) > 1 else GRID_STEP
    dlon = float(np.median(np.abs(np.diff(lonn)))) if len(lonn) > 1 else GRID_STEP
    ok_lat = (GRID_LAT >= lat.min() - dlat * 0.5) & (GRID_LAT <= lat.max() + dlat * 0.5)
    ok_lon = (GRID_LON >= lonn.min() - dlon * 0.5) & (GRID_LON <= lonn.max() + dlon * 0.5)
    return ok_lat[:, None] & ok_lon[None, :]


def _warn_coverage(lat, lon):
    key = (float(lat.min()), float(lat.max()))
    if key in _COVER_WARNED:
        return
    _COVER_WARNED.add(key)
    miss = GRID_LAT[(GRID_LAT < lat.min() - 0.13) | (GRID_LAT > lat.max() + 0.13)]
    if len(miss):
        print(f"  [warn] 源未覆盖目标纬度 {miss.min():.2f}~{miss.max():.2f}（源 {lat.min():.2f}"
              f"-{lat.max():.2f}）→ 这些行置 NaN，**不再复制边缘行**", flush=True)


def to_grid(lat, lon, arr, how="nearest"):
    arr = np.asarray(arr, dtype=np.float32)
    lat = np.asarray(lat, dtype=float); lon = np.asarray(lon, dtype=float)
    cov = _coverage(lat, lon)
    _warn_coverage(lat, lon)
    if how == "nearest":
        out = _slice_nearest(lat, lon, arr)
    else:
        out = _bilinear(lat, lon, arr).astype(np.float32)
    if out.ndim == 2:
        return np.where(cov, out, np.nan).astype(np.float32)
    return np.where(cov[None, :, :], out, np.nan).astype(np.float32)


# ------------------------------------------------------------------ 解码
def decode(path: Path, wanted: set, how: str) -> dict:
    """单文件 → {var: [(valid_time, (161,281) 数组)]}。规则与 extract.py 一致。"""
    found: dict = {}
    for ds in cfgrib.open_datasets(path, indexpath=""):
        ref = pd.Timestamp(ds.time.values)
        for v in ds.data_vars:
            if v not in wanted or v.startswith("avg_"):
                continue
            da = ds[v]
            if da.attrs.get("GRIB_stepType", "instant") != "instant":
                continue
            if "isobaricInhPa" in da.dims:
                if v not in ("icmr", "r"):
                    continue
                prefix = "icmr" if v == "icmr" else "rh"
                for lev in da.isobaricInhPa.values:
                    key2 = f"{prefix}{int(lev)}"
                    if key2 in found:
                        continue
                    sub = da.sel(isobaricInhPa=lev)
                    t = ref + pd.Timedelta(ds.step.values)
                    found[key2] = [(t, to_grid(sub.latitude.values,
                                               sub.longitude.values,
                                               sub.values, how))]
                continue
            if v == "r":
                continue
            key = var_key(v)
            if key in found:
                continue
            items = []
            if "step" in da.dims and da.sizes["step"] > 1:
                for k in range(da.sizes["step"]):
                    sub = da.isel(step=k)
                    items.append((ref + pd.Timedelta(sub.step.values),
                                  to_grid(sub.latitude.values,
                                          sub.longitude.values, sub.values, how)))
            else:
                items.append((ref + pd.Timedelta(ds.step.values),
                              to_grid(da.latitude.values, da.longitude.values,
                                      da.values, how)))
            found[key] = items
    return found


def build(source: str, files: list[Path], wanted: set, how: str, out: Path) -> bool:
    per: dict = {v: [] for v in wanted}
    for f in sorted(files):
        try:
            got = decode(f, wanted, how)
        except Exception as e:                                   # noqa: BLE001
            print(f"  [warn] {f.name}: {type(e).__name__}: {str(e)[:120]}", flush=True)
            continue
        for v, items in got.items():
            per.setdefault(v, []).extend(items)
    times = sorted({t for items in per.values() for t, _ in items})
    if not times:
        print(f"[{source}] 无数据", flush=True)
        return False
    tidx = {t: k for k, t in enumerate(times)}
    res = {"times": np.array([t.isoformat() for t in times])}
    for v, items in per.items():
        if not items:
            continue
        cube = np.full((len(times), NLAT, NLON), np.nan, dtype=np.float32)
        for t, a in items:
            cube[tidx[t]] = a
        res[v] = cube
    if source == "ecmwf" and "tcc" in res:
        res["tcc"] = res["tcc"] * 100.0
    out.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out, lat=GRID_LAT, lon=GRID_LON, **res)
    print(f"[{source}] {out.name}  times={len(times)}  "
          f"vars={sorted(v for v in res if v != 'times')}  "
          f"width={NLAT}×{NLON}={NLAT * NLON:,}  {out.stat().st_size / 1e6:.1f} MB",
          flush=True)
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cycle", required=True, help="如 2026101800")
    ap.add_argument("--source", choices=["gfs", "ecmwf", "cams"])
    ap.add_argument("--out", help="输出目录（默认 NAS，写不进去时可指向本地）")
    ap.add_argument("--raw", help="原始数据目录（默认 NAS）")
    args = ap.parse_args()
    raw, outdir = default_paths()
    if args.raw:
        raw = Path(args.raw)
    if args.out:
        outdir = Path(args.out)
    cyc = args.cycle

    jobs = []
    if not args.source or args.source == "gfs":
        jobs.append(("gfs", GFS_VARS, "nearest", sorted((raw / "gfs").glob(f"gfs_{cyc}_*.grib2"))))
    if not args.source or args.source == "ecmwf":
        jobs.append(("ecmwf", EC_VARS, "nearest", sorted((raw / "ecmwf").glob(f"ec_{cyc}_*.grib2"))))
    if not args.source or args.source == "cams":
        jobs.append(("cams", CAMS_VARS, "bilinear", sorted((raw / "cams").glob(f"cams_{cyc}_*.grib"))))

    for src, wanted, how, files in jobs:
        if not files:
            print(f"[{src}] 未找到 cycle={cyc} 的文件", flush=True)
            continue
        build(src, files, wanted, how, outdir / f"{src}_{cyc}.npz")
    return 0


if __name__ == "__main__":
    sys.exit(main())
