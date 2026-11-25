"""extract.py — GRIB2 → 40 城最近格点取值 → NPZ。

输入：data/raw/{gfs,ecmwf,cams}/ 下的 GRIB2 文件
输出：data/extract/{source}_{cycle}.npz
  - cities: (40,) 城市名
  - times:  (T,) 有效时刻 ISO 字符串（UTC）
  - 各变量: (T, 40) 数组；云量统一为百分比 0-100

用法：python pipeline/extract.py [--source gfs|ecmwf|cams] [--force]
"""
import argparse
import sys
import warnings
from pathlib import Path

import cfgrib
import numpy as np
import pandas as pd
import yaml

warnings.filterwarnings("ignore", category=FutureWarning)

ROOT = Path(__file__).resolve().parent.parent
CFG = yaml.safe_load((ROOT / "pipeline" / "config.yaml").read_text(encoding="utf-8"))

CITIES = CFG["cities"]
NAMES = np.array([c["name"] for c in CITIES])
RAW = ROOT / CFG["paths"]["raw"]
OUT = ROOT / CFG["paths"]["extract"]

GFS_VARS = {"lcc", "mcc", "hcc", "tcc", "icmr", "r", "r2", "pwat"}
# 云量已是百分比；icmr=冰混合比、r=相对湿度(%)（气压层，逐层拆成 rh{level}）、
# r2=2m 相对湿度（→ rh2m）、pwat=整层可降水量（M2-3 候选 v4 的 F13 水汽梯度所需）
EC_VARS = {"tcc", "tcwv"}                     # tcc 是 0-1，需 ×100
CAMS_VARS = {"aod550"}


def var_key(v: str) -> str:
    """非气压层变量的键名映射（气压层的 icmr/r 在调用前已按层拆分）。"""
    if v == "r2":
        return "rh2m"
    return v


def nearest_indices(lat_arr: np.ndarray, lon_arr: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """40 城在格点上的最近 (lat_idx, lon_idx)。"""
    lats = np.array([c["lat"] for c in CITIES])
    # EC 经度 -180..180，GFS 子集 70..140；统一把城市经度折进格点约定
    lon_min, lon_max = float(lon_arr.min()), float(lon_arr.max())
    lons = np.array([c["lon"] for c in CITIES])
    if lon_max <= 180.0:
        lons = ((lons + 180) % 360) - 180
    else:
        lons = lons % 360
    ii = np.argmin(np.abs(lat_arr[:, None] - lats[None, :]), axis=0)
    jj = np.argmin(np.abs(lon_arr[:, None] - lons[None, :]), axis=0)
    return ii, jj


# ------------------------------------------------------------------ 目标网格（0.25°）
# ★ 2026-10-18：为了让"城市数字"与"全国格点图"完全同源，CAMS 改为
#   「先双线性插值到 0.25° 目标网格节点，再取城市最近节点」。
#   目标网格必须与 pipeline/extract_grid.py 一致 —— 两边都从 config.region 推导。
GRID_STEP = 0.25
GRID_LAT = np.round(np.arange(CFG["region"]["bottomlat"],
                              CFG["region"]["toplat"] + 1e-9, GRID_STEP), 2)
GRID_LON = np.round(np.arange(CFG["region"]["leftlon"],
                              CFG["region"]["rightlon"] + 1e-9, GRID_STEP), 2)


def target_nodes() -> tuple[np.ndarray, np.ndarray]:
    """40 城各自最近的目标网格节点经纬度。"""
    lats = np.array([c["lat"] for c in CITIES])
    lons = np.array([c["lon"] for c in CITIES])
    ii = np.abs(GRID_LAT[:, None] - lats[None, :]).argmin(axis=0)
    jj = np.abs(GRID_LON[:, None] - lons[None, :]).argmin(axis=0)
    return GRID_LAT[ii], GRID_LON[jj]


def bilinear_at_nodes(lat: np.ndarray, lon: np.ndarray, arr: np.ndarray) -> np.ndarray:
    """在 40 城对应的目标节点上做双线性插值（arr 为 2D：(nlat, nlon)）。"""
    tlat, tlon = target_nodes()
    lon = np.where(lon > 180.0, lon - 360.0, lon)
    o = np.argsort(lon)
    lon, arr = lon[o], arr[:, o]          # arr 为 2D：(nlat, nlon)，lon 在最后一轴
    o = np.argsort(lat)
    lat, arr = lat[o], arr[o, :]          # lat 在第一轴
    yi = np.clip(np.searchsorted(lat, tlat) - 1, 0, len(lat) - 2)
    xi = np.clip(np.searchsorted(lon, tlon) - 1, 0, len(lon) - 2)
    y0, y1 = lat[yi], lat[yi + 1]
    x0, x1 = lon[xi], lon[xi + 1]
    wy = (tlat - y0) / (y1 - y0)
    wx = (tlon - x0) / (x1 - x0)
    a, b = arr[yi, xi], arr[yi + 1, xi]
    c, d = arr[yi, xi + 1], arr[yi + 1, xi + 1]
    return (((a * (1 - wx) + c * wx) * (1 - wy))
            + ((b * (1 - wx) + d * wx) * wy)).astype(np.float32)


def sample_2d(lat: np.ndarray, lon: np.ndarray, vals: np.ndarray,
              mode: str = "nearest") -> np.ndarray:
    """2D 场 → (40,) 城市值。mode='bilinear' 时按目标节点双线性。"""
    if mode == "bilinear":
        return bilinear_at_nodes(lat, lon, vals)
    ii, jj = nearest_indices(lat, lon)
    return vals[ii, jj].astype(np.float32)


def extract_grib_file(path: Path, wanted: set[str],
                      mode: str = "nearest") -> dict[str, list[tuple[pd.Timestamp, np.ndarray]]]:
    """从单个 GRIB 文件抽出 wanted 变量的 [(valid_time, 40城数组), ...]。

    单 step 文件（GFS/EC）每变量一条；多 step 文件（CAMS）逐 step 展开。
    跳过 avg_* 时间平均场，同名变量只取第一组（瞬时场）。
    """
    found: dict[str, list[tuple[pd.Timestamp, np.ndarray]]] = {}
    for ds in cfgrib.open_datasets(path, indexpath=""):
        ref = pd.Timestamp(ds.time.values)   # 每个 dataset 各自的时间基准
        for v in ds.data_vars:
            if v not in wanted or v.startswith("avg_"):
                continue
            da = ds[v]
            if da.attrs.get("GRIB_stepType", "instant") != "instant":
                continue
            if "isobaricInhPa" in da.dims:
                # 气压层数据集：icmr / r 逐层拆成 icmr{level} / rh{level}。
                # 必须【先于】通用键名去重处理：文件里 2m 版 r 会先出现并占用 "r" 键，
                # 若按旧顺序（先算 key 再判类型）多层 RH 会被整段跳过（2026-10-12 实测踩过）。
                if v not in ("icmr", "r"):
                    continue
                prefix = "icmr" if v == "icmr" else "rh"
                for lev in da.isobaricInhPa.values:
                    key2 = f"{prefix}{int(lev)}"
                    if key2 in found:
                        continue
                    sub = da.sel(isobaricInhPa=lev)
                    ii, jj = nearest_indices(sub.latitude.values, sub.longitude.values)
                    t = ref + pd.Timedelta(ds.step.values)
                    found[key2] = [(t, sub.values[ii, jj].astype(np.float32))]
                continue
            if v == "r":
                continue   # 2D 的 r 是 2m 相对湿度，统一走 r2（→rh2m），不在此处占键
            key = var_key(v)
            if key in found:
                continue
            items: list[tuple[pd.Timestamp, np.ndarray]] = []
            if "step" in da.dims and da.sizes["step"] > 1:
                for k in range(da.sizes["step"]):
                    sub = da.isel(step=k)
                    t = ref + pd.Timedelta(sub.step.values)
                    items.append((t, sample_2d(sub.latitude.values, sub.longitude.values,
                                               sub.values, mode)))
            else:
                t = ref + pd.Timedelta(ds.step.values)
                items.append((t, sample_2d(da.latitude.values, da.longitude.values,
                                           da.values, mode)))
            found[key] = items
    return found


def collect(source: str, files: list[Path], wanted: set[str]) -> dict[str, np.ndarray]:
    """多文件合并：返回 {var: (T,40)} + 'times'。"""
    # CAMS 0.4° 需要插值到 0.25° 目标网格，才能与全国格点图同源；GFS/EC 原生 0.25° 取最近点即可
    mode = "bilinear" if source == "cams" else "nearest"
    per_var: dict[str, list[tuple[pd.Timestamp, np.ndarray]]] = {v: [] for v in wanted}
    for f in sorted(files):
        try:
            got = extract_grib_file(f, wanted, mode)
        except Exception as e:
            print(f"  [warn] {f.name}: {e}", flush=True)
            continue
        for v, items in got.items():
            per_var.setdefault(v, []).extend(items)

    all_times = sorted({t for items in per_var.values() for t, _ in items})
    if not all_times:
        return {}
    t_idx = {t: k for k, t in enumerate(all_times)}
    result: dict[str, np.ndarray] = {"times": np.array([t.isoformat() for t in all_times])}
    for v, items in per_var.items():
        cube = np.full((len(all_times), len(NAMES)), np.nan, dtype=np.float32)
        for t, arr in items:
            cube[t_idx[t]] = arr
        result[v] = cube
    return result


def run_gfs(force: bool) -> None:
    cycles = sorted({f.name.split("_")[1] for f in (RAW / "gfs").glob("gfs_*.grib2")})
    for cyc in cycles:
        out = OUT / f"gfs_{cyc}.npz"
        if out.exists() and not force:
            print(f"[gfs] {cyc} 已存在，跳过", flush=True)
            continue
        files = sorted((RAW / "gfs").glob(f"gfs_{cyc}_*.grib2"))
        res = collect("gfs", files, GFS_VARS)
        if res:
            np.savez(out, cities=NAMES, **res)
            print(f"[gfs] {cyc}: {len(files)} 文件 -> {out.name} "
                  f"(times={len(res['times'])}, vars={[v for v in res if v != 'times']})", flush=True)


def run_ecmwf(force: bool) -> None:
    cycles = sorted({f.name.split("_")[1] for f in (RAW / "ecmwf").glob("ec_*.grib2")})
    for cyc in cycles:
        out = OUT / f"ecmwf_{cyc}.npz"
        if out.exists() and not force:
            print(f"[ec] {cyc} 已存在，跳过", flush=True)
            continue
        files = sorted((RAW / "ecmwf").glob(f"ec_{cyc}_*.grib2"))
        res = collect("ecmwf", files, EC_VARS)
        if res:
            if "tcc" in res:  # 0-1 → 百分比
                res["tcc"] = res["tcc"] * 100.0
            np.savez(out, cities=NAMES, **res)
            print(f"[ec] {cyc}: {len(files)} 文件 -> {out.name} "
                  f"(times={len(res['times'])}, vars={[v for v in res if v != 'times']})", flush=True)


def run_cams(force: bool) -> None:
    for f in sorted((RAW / "cams").glob("cams_*.grib")):
        cyc = f.stem.split("_")[1]
        out = OUT / f"cams_{cyc}.npz"
        if out.exists() and not force:
            print(f"[cams] {cyc} 已存在，跳过", flush=True)
            continue
        try:
            res = collect("cams", [f], CAMS_VARS)
        except Exception as e:
            print(f"  [warn] {f.name}: {e}", flush=True)
            continue
        if res:
            np.savez(out, cities=NAMES, **res)
            print(f"[cams] {cyc}: -> {out.name} "
                  f"(times={len(res['times'])}, vars={[v for v in res if v != 'times']})", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["gfs", "ecmwf", "cams"])
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    runners = {"gfs": run_gfs, "ecmwf": run_ecmwf, "cams": run_cams}
    for name, fn in runners.items():
        if args.source and args.source != name:
            continue
        fn(args.force)
    return 0


if __name__ == "__main__":
    sys.exit(main())
