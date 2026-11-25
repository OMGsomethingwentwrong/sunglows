"""calc_grid.py — 引擎的**全格点向量版**（G2：逐点化 ②③）。

与 `calc_index.calc_event` 的关系：**公式逐项照抄**，只把标量换成数组。
权重常量直接 `from calc_index import W`，保证与生产同源、不会各自漂移。

核心难点（逐点太阳几何）：
    东西跨 70°E–140°E ≈ 4.7 小时，每个格点有各自的日出日落时刻 →
    「事件窗口」变成**逐点掩膜**：mask = (t_k >= ev_h - pre) & (t_k <= ev_h + post)
    同一张图里东部与西部采样的是**不同时次的预报场**，这是物理正确的结果。

用法：
    from calc_grid import calc_grid
    out = calc_grid(vars_dict, lat2d, lon2d, event_type, date_utc)
    # vars_dict: {"gfs": {var: (T,nlat,nlon)}, "ec": {...}, "cams": {...}}
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import numpy as np

import calc_index as CI
import solar_vec as SV
from solar_vec import sun_azimuth_grid

W = CI.W
NAN = float("nan")

# 落库要带走的输入因子（= calc_grid 公式里真正读到的量）。
# 不含 pwat / rh300 / rh700 / rh2m / icmr700 / icmr850 / tcwv 之外的中层量：
# 它们没有进公式，存了也复算不出新东西，白占一倍空间。
FACTOR_KEYS = ("tcc", "mcc", "lcc", "hcc",
               "icmr300", "icmr400", "icmr500",
               "rh500", "rh850", "tcwv", "aod550")


def _nan_arr(shape):
    return np.full(shape, NAN, dtype=np.float64)


def _sample(vars_dict, times, lat, lon, ev_h, base_utc, wanted):
    """逐点窗口加权平均（对应 calc_event.sample_at 的向量版）。

    返回 {var: array}；权重 w = exp(-((elev-opt)/width)^2)，窗口外为 0；
    权重和≈0 时退化为「离事件时刻最近的时次」。
    """
    shape = np.broadcast(lat, lon).shape
    num = {v: np.zeros(shape) for v in wanted}
    den = {v: np.zeros(shape) for v in wanted}
    near_dt = {v: np.full(shape, np.inf) for v in wanted}
    near_v = {v: _nan_arr(shape) for v in wanted}

    lo_h = ev_h - W["window_pre_h"]
    hi_h = ev_h + W["window_post_h"]
    ev_ok = np.isfinite(ev_h)

    for k, t in enumerate(times):
        hk = (t - base_utc).total_seconds() / 3600.0
        in_win = (hk >= lo_h) & (hk <= hi_h) & ev_ok
        if not in_win.any():
            continue
        elev = SV.sun_elevation_grid(lat, lon, t)
        w = np.exp(-((elev - W["sun_elev_opt"]) / W["sun_elev_width"]) ** 2) * in_win
        dt_abs = np.abs(hk - ev_h)
        for v in wanted:
            cube = vars_dict.get(v)
            if cube is None:
                continue
            val = cube[k]
            ok = (w > 0) & np.isfinite(val)
            num[v] += np.where(ok, w * np.nan_to_num(val), 0.0)
            den[v] += np.where(ok, w, 0.0)
            better = ok & (dt_abs < near_dt[v])
            near_dt[v] = np.where(better, dt_abs, near_dt[v])
            near_v[v] = np.where(better, np.nan_to_num(val, nan=NAN), near_v[v])

    out = {}
    for v in wanted:
        good = den[v] > 1e-6
        out[v] = np.where(good, num[v] / np.where(good, den[v], 1.0), near_v[v])
    return out



# ---------------------------------------------------------------- U1 上游光路
def _shift_sample(field: np.ndarray, d_km: float, az_deg: float,
                  lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    """把场沿方位 az_deg 平移 d_km 后取样；越界填 NaN（绝不用 roll——roll 是循环的）。"""
    ny, nx = field.shape
    dlat = d_km * math.cos(math.radians(az_deg)) / 111.32
    dlon = d_km * math.sin(math.radians(az_deg)) / (
        111.32 * np.maximum(np.cos(np.radians(lat)), 0.05))
    step_lat = float(np.median(np.abs(np.diff(lat)))) or 0.25
    step_lon = float(np.median(np.abs(np.diff(lon)))) or 0.25
    dr = int(round(dlat / step_lat))
    dc = np.round(dlon / step_lon).astype(int)[:, None]      # 每行不同
    ri = np.arange(ny)[:, None] + dr
    ci = np.arange(nx)[None, :] + dc
    ok = (ri >= 0) & (ri < ny) & (ci >= 0) & (ci < nx)
    ri = np.clip(ri, 0, ny - 1) * np.ones((1, nx), dtype=int)
    ci = np.clip(ci, 0, nx - 1)
    out = np.full(field.shape, np.nan)
    out[ok] = field[ri[ok], ci[ok]]
    return out


def upstream_low_cloud(lcc: np.ndarray, lat: np.ndarray, lon: np.ndarray,
                       ev_h: np.ndarray) -> np.ndarray:
    """上游（太阳方向侧）低云加权均值。返回同形数组，全部越界时 NaN。"""
    lat = np.asarray(lat, dtype=float)
    lon = np.asarray(lon, dtype=float)
    if lat.ndim == 1:
        lat2d, lon2d = np.meshgrid(lat, lon, indexing="ij")
    else:                       # calc_grid 传进来的是 2D 网格
        lat2d, lon2d = lat, lon
    lat1d, lon1d = lat2d[:, 0], lon2d[0, :]
    az_sun = sun_azimuth_grid(lat2d, lon2d, ev_h)
    bands = W.get("u1_bands_km", (120.0, 250.0, 380.0))
    nbin = int(W.get("u1_bins", 24))
    d0 = float(W.get("u1_d0_km", 400.0))
    acc = np.zeros_like(lcc, dtype=float)
    wsum = np.zeros_like(lcc, dtype=float)
    for d in bands:
        for k in range(nbin):
            az = k * 360.0 / nbin
            w = np.cos(np.radians(az - az_sun)) ** 2 * math.exp(-d / d0)
            smp = _shift_sample(lcc, d, az, lat1d, lon1d)
            good = np.isfinite(smp)
            acc += np.where(good, w * np.nan_to_num(smp), 0.0)
            wsum += np.where(good, w, 0.0)
    return np.where(wsum > 1e-9, acc / np.maximum(wsum, 1e-12), np.nan)


def calc_grid(source_vars: dict, lat, lon, event_type: str,
              date_utc: datetime) -> dict:
    """全格点鲜艳度。

    source_vars = {"gfs": {...}, "ec": {...}, "cams": {...}}，
    每个 var 为 (T, ...) 数组，空间维度需与 lat/lon 广播一致。
    返回 dict：vivid / grade(由外部映射) / 中间量 mcc,lcc,hcc,tcc,aod
    """
    lat = np.asarray(lat, dtype=float)
    lon = np.asarray(lon, dtype=float)
    shape = np.broadcast(lat, lon).shape
    base = datetime(date_utc.year, date_utc.month, date_utc.day, tzinfo=timezone.utc)

    g = source_vars.get("gfs") or {}
    e = source_vars.get("ec") or {}
    a = source_vars.get("cams") or {}
    times = source_vars.get("times") or (source_vars.get("gfs") or {}).get("times")
    if times is None:
        raise ValueError("calc_grid 需要 times（顶层或 gfs 内）")


    # ---- 逐点事件时刻（小时）→ 逐点窗口 ----
    ev_h = SV.sun_event_hours(lat, lon, date_utc, event_type)
    # ★★ 2026-10-19 修复（重要）：sun_event_hours 返回「当日 00:00 UTC 起的小时数」
    #   并被 %24 收敛到 [0,24)，丢掉了"到底属于哪个 UTC 日"。
    #   中国日出发生在 UTC 前一日 21–01 时，直接 base+ev_h 会整整**晚 24 小时**：
    #     · 东经 90° 以东全部命中（边界正是当地日出 = UTC 00:00 处）；
    #     · 「今晨」实际画的是次日凌晨的云况；
    #     · 「明晨」更是超出预报时效 → 东部 2/3 全 NaN（实测 69% 缺测）；
    #     · 图上「数据获取比例」仍显示 100%，因为它只查事件时刻是否落在时间轴内。
    #   修法：按北京时间日期回卷——BJT = ev_h + 8，≥24 说明落到次日，减 24 小时。
    #   日落不受影响（中国日落 ev_h≈9–12，远小于阈值 16）。
    ev_h = np.where(ev_h + 8.0 >= 24.0, ev_h - 24.0, ev_h)

    # ★ 各源时间轴不同（GFS 3h、CAMS 也是 3h 但起点可能不同、EC 同 GFS），
    #   必须**逐源**用自己的 times 采样，否则 AOD 会取错时次（实测 0.109 vs 0.276）。
    wanted = ["tcc", "mcc", "lcc", "hcc", "icmr300", "icmr400", "icmr500",
              "rh500", "rh850", "tcwv", "aod550"]
    s: dict = {}
    for src in ("gfs", "ec", "cams"):
        d = source_vars.get(src) or {}
        tv = d.get("times")
        vv = {k: np.asarray(d[k], dtype=float) for k in d if k != "times"}
        if tv is None or not vv:
            continue
        got = _sample(vv, tv, lat, lon, ev_h, base, list(vv))
        for k, arr in got.items():
            if k not in s:                       # 优先级 gfs > ec > cams
                s[k] = arr
        if src == "ec" and "tcc" in got:
            s["_ec_tcc"] = got["tcc"]

    def getv(k):
        return s.get(k, _nan_arr(shape))


    tcc = getv("tcc")
    # EC 总云量兜底（GFS 缺失时）
    if "_ec_tcc" in s:
        tcc = np.where(np.isfinite(tcc), tcc, s["_ec_tcc"])
    mcc, lcc, hcc = getv("mcc"), getv("lcc"), getv("hcc")

    valid = np.isfinite(tcc) & (np.isfinite(mcc) | np.isfinite(hcc))

    mcc = np.where(np.isfinite(mcc), mcc, 0.0)
    lcc = np.where(np.isfinite(lcc), lcc, 0.0)
    hcc = np.where(np.isfinite(hcc), hcc, 0.0)
    aod = np.where(np.isfinite(getv("aod550")), getv("aod550"), 0.3)

    # ---- 因子链（逐项对应 calc_index.calc_event）----
    raw_cloud = (W["cloud_mid"] * mcc + W["cloud_high"] * hcc
                 - W["cloud_low_penalty"] * lcc) / W["cloud_norm"]
    raw_cloud = np.clip(raw_cloud, 0.0, W["cloud_cap"])

    sat = np.minimum((W["cloud_mid"] * mcc + W["cloud_high"] * hcc) / W["sat_norm"], 1.0)
    resp = np.exp(-((sat - W["sat_opt"]) / W["sat_width"]) ** 2)
    gate = np.exp(-(np.maximum(0.0, sat - W["oc_gate_start"]) / W["oc_gate_width"]) ** 2)
    gate = np.maximum(W["oc_gate_floor"], gate)

    if W.get("v41_enable"):
        i3, i4, i5 = getv("icmr300"), getv("icmr400"), getv("icmr500")
        have = np.isfinite(i3) & np.isfinite(i4) & np.isfinite(i5)
        tot = np.where(have, np.nan_to_num(i3) + np.nan_to_num(i4) + np.nan_to_num(i5), 0.0)
        frac = np.where(tot > 0, (np.nan_to_num(i3) + np.nan_to_num(i4)) / np.where(tot > 0, tot, 1), 0.0)
        veto_ok = (tot >= W["v41_veto_ice_min"]) & (lcc <= W["v41_veto_lcc_max"]) \
            & np.isfinite(aod) & (aod <= W["v41_veto_aod_max"])
        pass_thru = have & (tot >= W["v41_screen_ice_min"]) \
            & (frac >= W["v41_screen_frac"]) & veto_ok
        resp = np.where(pass_thru, np.maximum(resp, W["v41_screen_resp_floor"]), resp)
        gate = np.where(pass_thru, np.maximum(gate, W["v41_screen_gate_floor"]), gate)

    # ---- E1：中云幕布（饱和面积，借鉴 Skyglow）---- 与 calc_index 同参数
    if W.get("e1_enable"):
        mid_deck = (mcc >= W["e1_mid_mcc"]) & (lcc <= W["e1_mid_lcc"])
        curtain = 1.0 - np.exp(-(np.nan_to_num(mcc) / 100.0) / W["e1_mid_k"])
        resp = np.where(mid_deck, np.maximum(resp, curtain), resp)
        gate = np.where(mid_deck, np.maximum(gate, W["e1_mid_gate"]), gate)

    cloud = raw_cloud * resp * gate

    high_share = (hcc + 1.0) / (mcc + hcc + 1.0)
    cbh = W["cbh_base"] + W["cbh_span"] * high_share
    occl = 1.0 - W["occl_strength"] * (lcc / 100.0) * ((mcc + hcc) / 200.0)

    if W.get("v41_enable"):
        aod_f = np.where(~np.isfinite(aod), 1.0,
                         np.where(aod <= W["aod_opt"], 1.0,
                                  np.exp(-W["v41_aod_k"] * (aod - W["aod_opt"]))))
    else:
        aod_f = np.maximum(W["aod_floor"],
                           np.exp(-((aod - W["aod_opt"]) / W["aod_width"]) ** 2))

    ice = np.nan_to_num(getv("icmr300")) + np.nan_to_num(getv("icmr400")) + np.nan_to_num(getv("icmr500"))
    ice_ok = np.isfinite(getv("icmr300"))
    ice = np.where(ice_ok, ice, NAN)
    hiwp = np.where(~ice_ok | (ice <= 0), 1.0,
                    np.where(ice <= W["hiwp_thin"], W["hiwp_boost"],
                             np.where(ice >= W["hiwp_thick"], W["hiwp_damp"],
                                      W["hiwp_boost"] + (W["hiwp_damp"] - W["hiwp_boost"])
                                      * (ice - W["hiwp_thin"])
                                      / (W["hiwp_thick"] - W["hiwp_thin"]))))

    vivid = W["scale"] * cloud * cbh * occl * aod_f * hiwp * W["regional_bias"]

    # ---- U1 上游光路（借鉴 Skyglow）----
    # 物理：光从太阳方向斜穿大气过来，所以**太阳那一侧的低云才是遮挡源**。
    # 现引擎只看本地低云，看不到 200~400 km 外挡在光路上的低云带。
    # 实现：沿太阳方位 120/250/380 km 三档 × 24 个方位取环带采样，
    #       权重 = cos²(与太阳方位夹角) × exp(-d/400km)，求"上游低云"加权均值。
    # ★ 未验证：历史 838 事件的 extract 只有 40 城点位、无格点场，
    #   而格点数据从 10-17 才开始、真值到 10-15 断供 → **零重叠，无法做统计验收**。
    if W.get("u1_enable"):
        SV.set_declination(date_utc)
        up = upstream_low_cloud(lcc, lat, lon, ev_h)
        u1_f = 1.0 - W["u1_low_penalty"] * np.clip(np.nan_to_num(up) / 100.0, 0.0, 1.0)
        vivid = vivid * np.where(np.isfinite(up), u1_f, 1.0)

    if W.get("v41_enable"):
        pen = (hcc < W["v41_scr_hcc"]) & (~np.isfinite(getv("icmr300"))
                                          | (np.nan_to_num(getv("icmr300"), nan=-1) < W["v41_scr_min"]))
        vivid = np.where(pen, vivid * W["v41_scr_penalty"], vivid)
        rh5, rh8 = getv("rh500"), getv("rh850")
        have_rh = np.isfinite(rh5) & np.isfinite(rh8)
        grad = np.where(have_rh, np.nan_to_num(rh5) - np.nan_to_num(rh8), 0.0)
        vivid = np.where(have_rh & (grad >= W["v41_f13_hi"]), vivid * W["v41_f13_bonus"], vivid)
        vivid = np.where(have_rh & (grad <= 0), vivid * W["v41_f13_penalty"], vivid)

    vivid = np.where(valid, vivid, NAN)
    # ★ 2026-10-19：把「事件时刻的输入因子」一并带出去，供落库做历史回测用。
    #   只带引擎真正消费的 11 个（FACTOR_KEYS），不带全部 21 个——
    #   体积差一倍，而没进公式的变量对复算毫无用处。
    factors = {k: s[k] for k in FACTOR_KEYS if k in s}
    return {"vivid": vivid, "valid": valid, "tcc": tcc, "mcc": mcc, "lcc": lcc,
            "hcc": hcc, "aod": aod, "ev_h": ev_h, "factors": factors}
