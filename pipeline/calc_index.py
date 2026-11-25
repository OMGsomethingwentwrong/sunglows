"""calc_index.py — 6 因子占位版引擎（V1.0 占位，M2 对照 sunsetbot 调优）。

⚠️ 占位声明：本版权重为工程骨架，数值准确性未经对照验证。
   M2 里程碑的核心工作就是拉 sunsetbot API 逐城对照、校准 W 中的权重。

输入：data/extract/{gfs,ecmwf,cams}_*.npz（40 城 × 时次）
输出：list[ForecastRow] -> 交给 store.py 落库

因子（决策文档 §4.2）：
  1 分层云量    中高云透光被照亮是"烧"的本体；低云遮挡减分
  2 云底高度    占位代理：高云占比越高，等效云底越高
  3 层间遮挡    低云+高云同时厚时，低云挡住高云照明
  4 AOD         适度增色（~0.15-0.3 最佳），过浑浊减分
  5 太阳几何    格点经纬度+UTC 逐点算；事件窗口内按高度角加权取样
  6 区域修正    占位 1.0（M2 用 IDW 锚点标定）
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
import math

import numpy as np
import yaml
from dataclasses import dataclass, field

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))
from solar import sun_elevation, sun_event_time  # noqa: E402

CFG = yaml.safe_load((ROOT / "pipeline" / "config.yaml").read_text(encoding="utf-8"))
CITIES = CFG["cities"]
EXTRACT = ROOT / CFG["paths"]["extract"]
BJT = timezone(timedelta(hours=8))

# ============ 占位权重（M2 调优只动这里） ============
W = {
    "cloud_mid": 0.6,        # 中云贡献
    "cloud_high": 0.9,       # 高云贡献（最易被照亮出颜色）
    "cloud_low_penalty": 0.8,  # 低云遮挡惩罚
    "cloud_norm": 90.0,      # 云量归一化分母
    "cloud_cap": 1.2,        # 云因子上限
    "cbh_base": 0.5,         # 云底高因子基线
    "cbh_span": 0.35,        # 云底高因子弹性
    "occl_strength": 0.5,    # 层间遮挡强度
    "aod_opt": 0.25,         # AOD 最优点
    "aod_width": 0.30,       # AOD 高斯宽度
    "aod_floor": 0.25,       # AOD 因子下限
    "sun_elev_opt": -2.0,    # 黄金高度角（照明甜点）
    "sun_elev_width": 2.5,   # 高度角高斯权重宽度
    "sat_opt": 0.45,         # 中高云覆盖率甜点（M2-2 定稿 C8：甜点下移，中覆盖为优）
    "sat_width": 0.30,       # 饱和度响应宽度（C8）
    "sat_norm": 100.0,       # 饱和度归一化分母（C8：150→100，全覆盖不再落在甜点）
    "oc_gate_start": 0.72,   # 阴天闸门起点（C8：sat>0.72 开始衰减）
    "oc_gate_width": 0.15,   # 阴天闸门衰减宽度（C8）
    "oc_gate_floor": 0.45,   # 阴天闸门衰减下限（C8：高覆盖保底给分，防真烧误杀）
    "hiwp_thin": 1e-5,       # M2-2.5 高云冰水路径"薄"阈值（icmr300+400+500, kg/kg）
    "hiwp_thick": 1e-4,      # "厚"阈值
    "hiwp_boost": 1.0,       # 薄冰加成（>1 加分；默认 1=不介入）
    "hiwp_damp": 1.0,        # 厚冰衰减（<1 减分；默认 1=不介入）
    "window_pre_h": 3.0,     # 事件前取样窗口（小时）
    "window_post_h": 1.5,    # 事件后取样窗口
    "regional_bias": 1.0,    # 区域偏差修正（占位）
    "scale": 2.5,            # 量纲基准
    # ======== v4.1-C（2026-10-15 拟定，保存召回档；总开关关掉即回到 C8）========
    # 依据：生产口径 1251 事件横评，C8 → v4.1-C：MAE 0.070→0.054、召回@0.4 19%→50%、
    #       大烧@0.6 33%→100%、误报 77→55；测评工具 tools/_b3_multivar_disc.py / _b4_disc_final.py
    "v41_enable": True,          # 总开关（回滚：置 False = 完全回到 C8 行为）
    "v41_aod_k": 4.0,            # P0-B：AOD 单向衰减斜率（≤aod_opt 不罚；缺失取中性 1.0）
    "v41_scr_hcc": 90.0,         # F8 无高云银幕：高云量低于此值…
    "v41_scr_min": 1e-7,         # …且 icmr300 低于此值 → 判为无银幕
    "v41_scr_penalty": 0.7,      # 轻扣（0.7：既能压误报又不误杀中层云型真烧）
    "v41_screen_frac": 0.85,     # F15 银幕放行：上限两层(300+400hPa)冰占比 ≥
    "v41_screen_ice_min": 1e-6,  # 且冰总量 ≥（防空数据误触发）
    "v41_screen_resp_floor": 0.7,  # 放行后 resp 抬到
    "v41_screen_gate_floor": 0.9,  # 放行后 gate 抬到
    "v41_veto_ice_min": 2e-5,    # ★ veto①：冰总量 ≥（最强判别量，TP 中位 4.6e-5 vs FP 1.1e-5）
    "v41_veto_lcc_max": 30.0,    # veto②：低云 ≤（地平线遮挡）
    "v41_veto_aod_max": 0.4,     # veto③：AOD ≤（雾霾；缺失视为不满足，不放行）
    "v41_f13_hi": 30.0,          # F13 湿度梯度：rh500-rh850 ≥ → 加成
    "v41_f13_bonus": 1.15,
    "v41_f13_penalty": 0.5,      # 梯度 ≤0 → 衰减
    # ======== H7 邻域孤峰判据（2026-10-18 上线；开关关掉即回到纯 v4.1-C）========
    # 依据：作者 2024-05-21 原话"本地是邻域里唯一的亮点 → 容易鸽"。
    # 验证：两阶段同轮口径 n=838，MAE 0.067→0.060、误报 47→41、精确率 17%→20%，
    #       召回@0.4 50%、大烧@0.6 100% 均不变（tools/_h7_twopass.py、logs/h7_twopass.log）。
    "h7_enable": True,           # 总开关（回滚：置 False）
    "h7_radius_km": 500.0,       # 邻域半径
    "h7_pct_thr": 0.9,           # 本地值在邻域中的分位阈值（≥ → 判为孤峰）
    "h7_factor": 0.7,            # 孤峰惩罚系数（温和档：对真烧伤害最小）
    "h7_min_nb": 3,              # 邻域有效样本下限
    "h7_skip_mid_deck": False,   # 满覆盖中云带豁免 H7（与 E1 配套的交互项）
    # ======== E1 中层云幕布（2026-10-21 借鉴 Skyglow；开关关掉即回到 v4.1-C+H7）========
    # 依据：16 个正样本里 3 个「满覆盖但真烧了」（兰州×2、西安）全被高斯 resp 压死——
    #   sat>0.9 时 resp 数学上必然塌到 0.03~0.08，无论后面乘什么都是死。
    # Skyglow 的相反做法：中高云云量 = 可染色面积（**饱和响应**，不惩罚满覆盖），
    #   低云才做遮挡。这里只借「饱和响应」这一半，且限定在「中云铺满 + 低云几乎为零」
    #   的窄条件下（mcc>=80 且 lcc<=10），避免把「真阴天」也放出来。
    # 生产口径 n=838 实测：MAE 0.063→0.078、召回@0.4 44%→50%、误报 46→63、大烧漏报 0。
    #   ★ 召回增量只有 +1 个事件（16 个正样本），统计上不显著，属方向性收益。
    "e1_enable": False,          # ★ 实测零收益（召回 50%→50%、误报 52→65、MAE 0.070→0.086）→ 默认关
    "e1_mid_mcc": 80.0,          # 中云幕布门槛（%）
    "e1_mid_lcc": 10.0,          # 要求低云几乎为零（%）
    "e1_mid_k": 0.55,            # 饱和速度：mcc=100 → curtain=0.84
    "e1_mid_gate": 0.95,         # 放行后阴天闸门抬到
    "e1_hi_hcc": 85.0,           # 高云满幕门槛（%）：整片卷层云/密卷云也是经典大烧幕布
    "e1_hi_lcc": 10.0,           # 要求低云几乎为零（%）
    "e1_hi_resp": 0.85,          # 放行后 resp 抬到
    "e1_hi_gate": 0.95,          # 放行后 gate 抬到
    # ======== U1 上游光路（2026-10-21 借鉴 Skyglow；仅格点引擎 calc_grid 实现）========
    # Skyglow：沿太阳方位 120/250/380 km 三档 × 24 点，按 cos²(方位差) × exp(-d/400km) 加权。
    # 我们只用其中「上游低云」这一路：光从太阳侧过来，那边的低云才是遮挡源。
    # ★ 默认关闭：历史 838 事件无格点场、格点数据与真值零重叠 → 无法做统计验收。
    #   开启后需先跑 tools/_u1_grid_probe.py 看影响面，再决定是否进生产。
    "u1_enable": False,          # 总开关
    "u1_bands_km": (120.0, 250.0, 380.0),
    "u1_bins": 24,               # 方位分箱
    "u1_d0_km": 400.0,           # 距离衰减尺度
    "u1_low_penalty": 0.45,      # 上游低云 100% 时的最大扣减比例
    # ======== C1 标定层（2026-10-21 评估结论：**不可用**，保留开关与代码备查）========
    # 实测（5 折按日期分组，n=874）：岭回归 log1p(y) 把 MAE 从 0.061 压到 0.040，
    #   但**召回@0.4 归零**（16 个正例一个都报不出）；加权岭回归 α=50 勉强回到 44%、
    #   精确率只剩 10%、MAE 0.142。根因：838 样本 16 正例，回归把一切拉向 0，
    #   且基线自身排序 AUC 已达 0.815，任何单调重标定都只能在同一条 ROC 上挪操作点，
    #   而阈值表显示：0.4→0.15 报出数翻倍（46→92）只多捞回 1 个 → ROC 是平的。
    # 结论：等正样本 ≥50 再来。代码与系数文件见 pipeline/calib.py。
    "c1_enable": False,
}

GRADES = [
    (2.0, "世纪大烧"), (1.5, "大烧"), (1.0, "典型大烧"), (0.6, "中到大烧"),
    (0.4, "中等烧"), (0.2, "中小烧"), (0.05, "小烧"), (0.0, "无明显烧"),
]


def grade_of(v: float) -> str:
    for th, name in GRADES:
        if v >= th:
            return name
    return "无明显烧"


@dataclass
class ForecastRow:
    city: str
    event_type: str          # sunrise / sunset
    event_time_utc: str      # ISO
    event_time_bjt: str      # ISO（展示层）
    vividness: float
    grade: str
    aod: float
    tcc: float
    mcc: float
    lcc: float
    hcc: float
    tcwv: float
    sources: str             # 实际用到的数据源，如 "gfs+ec+cams"
    model_cycle: str
    extras: dict = field(default_factory=dict)


def load_npz(source: str) -> dict | None:
    files = sorted(EXTRACT.glob(f"{source}_*.npz"))
    if not files:
        return None
    z = np.load(files[-1], allow_pickle=True)  # 最新 cycle
    cycle = files[-1].stem.split("_", 1)[1]
    return {"cycle": cycle, "cities": list(z["cities"]),
            "times": [datetime.fromisoformat(t).replace(tzinfo=timezone.utc) for t in z["times"]],
            "vars": {k: z[k] for k in z.keys() if k not in ("cities", "times")}}


def sample_at(data: dict, city_idx: int, t_lo: datetime, t_hi: datetime,
              lat: float, lon: float, event_utc: datetime) -> dict[str, float]:
    """事件窗口内取变量值。

    首选：按太阳高度角高斯权重加权平均（照明甜点附近的时次主导）；
    兜底：窗口内权重和≈0（3 小时间隔的格点常落在甜点之外）时，取离事件时刻最近的时次。
    """
    times = data["times"]
    out: dict[str, list[tuple[float, float]]] = {v: [] for v in data["vars"]}
    nearest: dict[str, tuple[float, float]] = {}  # var -> (|dt|, val)
    for k, t in enumerate(times):
        if not (t_lo <= t <= t_hi):
            continue
        elev = sun_elevation(lat, lon, t)
        w = float(np.exp(-((elev - W["sun_elev_opt"]) / W["sun_elev_width"]) ** 2))
        dt_abs = abs((t - event_utc).total_seconds())
        for v, cube in data["vars"].items():
            val = cube[k, city_idx]
            if np.isnan(val):
                continue
            out[v].append((w, float(val)))
            if v not in nearest or dt_abs < nearest[v][0]:
                nearest[v] = (dt_abs, float(val))
    result = {}
    for v, items in out.items():
        wsum = sum(w for w, _ in items)
        if wsum > 1e-6:
            result[v] = sum(w * x for w, x in items) / wsum
        elif v in nearest:
            result[v] = nearest[v][1]
        else:
            result[v] = float("nan")
    return result


def calc_event(city: dict, event_type: str, event_utc: datetime,
               gfs: dict | None, ec: dict | None, cams: dict | None,
               cycle_tag: str) -> ForecastRow | None:
    lat, lon = city["lat"], city["lon"]
    t_lo = event_utc - timedelta(hours=W["window_pre_h"])
    t_hi = event_utc + timedelta(hours=W["window_post_h"])
    ci = [c["name"] for c in CITIES].index(city["name"])

    g = sample_at(gfs, ci, t_lo, t_hi, lat, lon, event_utc) if gfs else {}
    e = sample_at(ec, ci, t_lo, t_hi, lat, lon, event_utc) if ec else {}
    a = sample_at(cams, ci, t_lo, t_hi, lat, lon, event_utc) if cams else {}

    tcc = g.get("tcc", float("nan"))
    mcc, lcc, hcc = g.get("mcc", float("nan")), g.get("lcc", float("nan")), g.get("hcc", float("nan"))
    if np.isnan(tcc) and not np.isnan(e.get("tcc", float("nan"))):
        tcc = e["tcc"]  # GFS 缺失时 EC 总云量兜底（降级路径）
    if np.isnan(tcc) or (np.isnan(mcc) and np.isnan(hcc)):
        return None  # 云量数据全缺，本事件跳过

    mcc = 0.0 if np.isnan(mcc) else mcc
    lcc = 0.0 if np.isnan(lcc) else lcc
    hcc = 0.0 if np.isnan(hcc) else hcc
    aod = a.get("aod550", 0.3)  # CAMS 缺失时保守默认
    tcwv = e.get("tcwv", float("nan"))

    # 因子 1：分层云量（中高云为正向，低云遮挡惩罚）
    raw_cloud = (W["cloud_mid"] * mcc + W["cloud_high"] * hcc - W["cloud_low_penalty"] * lcc) / W["cloud_norm"]
    raw_cloud = float(np.clip(raw_cloud, 0.0, W["cloud_cap"]))
    # 饱和度响应：中高云铺满（阴沉）不出颜色，部分覆盖（~60%）才是甜点
    # —— 2026-09-17 对照 sunsetbot 首案：上海 mcc/hcc≈100% 实为阴天，线性响应严重高估
    sat = min((W["cloud_mid"] * mcc + W["cloud_high"] * hcc) / W["sat_norm"], 1.0)
    resp = float(np.exp(-((sat - W["sat_opt"]) / W["sat_width"]) ** 2))
    # 阴天闸门（M2-2）：中高云接近全覆盖时强衰减——hcc≥80 桶实测偏置 +0.78（Y≈0）
    gate = float(np.exp(-(max(0.0, sat - W["oc_gate_start"]) / W["oc_gate_width"]) ** 2))
    gate = max(W["oc_gate_floor"], gate)
    # ---- v4.1-C：F15 高云银幕放行 + 三条件 veto（冰总量 / 低云 / AOD）----
    # 满覆盖时 resp 数学上必然塌到 exp(-3.36)=0.035，把"满覆盖 + 薄卷云"型真烧误杀。
    # 放行条件：冰集中在上限两层（薄卷云=银幕），且 冰总量足 ∧ 低云少 ∧ 无雾霾。
    if W.get("v41_enable"):
        i3 = g.get("icmr300", float("nan"))
        i4 = g.get("icmr400", float("nan"))
        i5 = g.get("icmr500", float("nan"))
        if i3 == i3 and i4 == i4 and i5 == i5:
            tot = i3 + i4 + i5
            if tot >= W["v41_screen_ice_min"]:
                frac = (i3 + i4) / tot
                veto_ok = (tot >= W["v41_veto_ice_min"]
                           and lcc <= W["v41_veto_lcc_max"]
                           and aod == aod and aod <= W["v41_veto_aod_max"])
                if frac >= W["v41_screen_frac"] and veto_ok:
                    resp = max(resp, W["v41_screen_resp_floor"])
                    gate = max(gate, W["v41_screen_gate_floor"])
    # ---- E1：中云幕布（饱和面积，借鉴 Skyglow）----
    # 只处理「中云铺满、低云近零」这一族：整片高积云/高层云是经典大烧幕布，
    # 但高斯 resp 在 sat≈0.95 处只剩 0.03，等于判死。这里给它一条饱和旁路。
    mid_deck = bool(W.get("e1_enable") and mcc >= W["e1_mid_mcc"]
                    and lcc <= W["e1_mid_lcc"])
    if mid_deck:
        curtain = 1.0 - math.exp(-(mcc / 100.0) / W["e1_mid_k"])
        resp = max(resp, curtain)
        gate = max(gate, W["e1_mid_gate"])
    # 高云满幕：整片卷层云（hcc 满、低云近零）同样是幕布，高斯 resp 在此塌到 0.03
    if W.get("e1_enable") and hcc >= W["e1_hi_hcc"] and lcc <= W["e1_hi_lcc"]:
        resp = max(resp, W["e1_hi_resp"])
        gate = max(gate, W["e1_hi_gate"])
        mid_deck = True
    cloud = raw_cloud * resp * gate
    # 因子 2：云底高度代理（高云占比）
    high_share = (hcc + 1.0) / (mcc + hcc + 1.0)
    cbh = W["cbh_base"] + W["cbh_span"] * high_share
    # 因子 3：层间照明遮挡
    occl = 1.0 - W["occl_strength"] * (lcc / 100.0) * ((mcc + hcc) / 200.0)
    # 因子 4：AOD
    if W.get("v41_enable"):
        # P0-B：单向衰减 + 缺失中性。原式 max(0.25, exp(...)) 在 aod=NaN 时返回 0.25
        #（= 按重度雾霾罚 4 倍）——AOD 缺失被系统性误罚，17 个真烧里 9 个中招。
        if aod != aod:
            aod_f = 1.0
        elif aod <= W["aod_opt"]:
            aod_f = 1.0
        else:
            aod_f = float(np.exp(-W["v41_aod_k"] * (aod - W["aod_opt"])))
    else:
        aod_f = max(W["aod_floor"], float(np.exp(-((aod - W["aod_opt"]) / W["aod_width"]) ** 2)))
    # 因子 7（M2-2.5）：高云冰水路径代理——薄冰透光加分、厚冰遮天减分
    ice = sum(g.get(f"icmr{lv}", 0.0) for lv in (300, 400, 500))
    if np.isnan(ice) or ice <= 0:
        hiwp = 1.0  # 缺数据不介入
    elif ice <= W["hiwp_thin"]:
        hiwp = W["hiwp_boost"]
    elif ice >= W["hiwp_thick"]:
        hiwp = W["hiwp_damp"]
    else:
        f = (ice - W["hiwp_thin"]) / (W["hiwp_thick"] - W["hiwp_thin"])
        hiwp = W["hiwp_boost"] + (W["hiwp_damp"] - W["hiwp_boost"]) * f
    # 因子 5：太阳几何已体现在窗口加权（sample_at）
    # 因子 6：区域偏差（占位）
    reg = W["regional_bias"]

    vivid = W["scale"] * cloud * cbh * occl * aod_f * hiwp * reg
    # ---- v4.1-C：F8 无高云银幕轻扣 + F13 湿度梯度 ----
    if W.get("v41_enable"):
        ice300 = g.get("icmr300", float("nan"))
        if hcc < W["v41_scr_hcc"] and (ice300 != ice300 or ice300 < W["v41_scr_min"]):
            vivid *= W["v41_scr_penalty"]          # 没高云也没冰 → 不可能有银幕
        rh5, rh8 = g.get("rh500", float("nan")), g.get("rh850", float("nan"))
        if rh5 == rh5 and rh8 == rh8:
            grad = rh5 - rh8
            if grad >= W["v41_f13_hi"]:
                vivid *= W["v41_f13_bonus"]        # 上湿下干 = 高空气湿当银幕、低层通透
            elif grad <= 0:
                vivid *= W["v41_f13_penalty"]
    # ---- C1 标定层（默认关闭；系数由 tools/calib_fit.py 生成）----
    if W.get("c1_enable"):
        try:
            import calib
            vivid = calib.apply(vivid, {
                "mcc": mcc, "hcc": hcc, "lcc": lcc, "aod550": aod,
                "icmr300": g.get("icmr300", float("nan")),
                "icmr400": g.get("icmr400", float("nan")),
                "icmr500": g.get("icmr500", float("nan")),
                "rh500": g.get("rh500", float("nan")),
                "rh850": g.get("rh850", float("nan"))})
        except Exception:  # noqa: BLE001  标定是可选层，出错不影响主链路
            pass
    vivid = round(float(vivid), 3)

    bjt = event_utc.astimezone(BJT)
    used = "+".join(s for s, d in [("gfs", gfs), ("ec", ec), ("cams", cams)] if d)
    return ForecastRow(
        city=city["name"], event_type=event_type,
        event_time_utc=event_utc.isoformat(), event_time_bjt=bjt.isoformat(),
        vividness=vivid, grade=grade_of(vivid),
        aod=round(aod, 3), tcc=round(float(tcc), 1), mcc=round(float(mcc), 1),
        lcc=round(float(lcc), 1), hcc=round(float(hcc), 1),
        tcwv=(round(float(tcwv), 1) if not np.isnan(tcwv) else -1.0),
        sources=used, model_cycle=cycle_tag,
        extras={"e1_mid_deck": mid_deck} if W.get("e1_enable") else {})


def upcoming_events(now_utc: datetime) -> list[tuple[str, datetime, str]]:
    """今明两天的朝/晚事件（按北京时间计"日"，已过 3h 以上的事件剔除）。"""
    now_bjt = now_utc.astimezone(BJT)
    days = [now_bjt.date(), now_bjt.date() + timedelta(days=1)]
    out = []
    for city in CITIES:
        for d in days:
            for et in ("sunrise", "sunset"):
                # 事件按"北京时间的日期"取，但太阳时刻用 UTC 日期近似枚举（±1 天容差）
                for dd in (d, d - timedelta(days=1), d + timedelta(days=1)):
                    t = sun_event_time(city["lat"], city["lon"], dd, et)
                    if t is None:
                        continue
                    if t.astimezone(BJT).date() == d and t > now_utc - timedelta(hours=3):
                        out.append((city["name"], t, et))
                        break
    return out


def _dist_km(c1: dict, c2: dict) -> float:
    dy = (c2["lat"] - c1["lat"]) * 111.0
    dx = (c2["lon"] - c1["lon"]) * 111.0 * math.cos(math.radians(c1["lat"]))
    return math.hypot(dx, dy)


def apply_h7(rows: list) -> list:
    """H7 邻域孤峰判据（两阶段·同轮口径）。

    作者 2024-05-21 原话：本地是邻域里唯一的亮点（周围都差、只有本地报得好）时容易放鸽子。
    实现：取**同一轮、同事件日期、同类型（朝/晚）**的其它城市值作邻域基准，
          本地值在邻域中的分位 p >= h7_pct_thr 且邻域样本 >= h7_min_nb → vivid *= h7_factor。

    为什么必须两阶段：邻域基准只能用"本轮同时算出的值"。若改读 index.db 里已落库的值，
    会混入事件发生**之后**的轮次（未来信息泄露），且邻域城市常缺记录（覆盖率仅 33%）。
    """
    if not W.get("h7_enable"):
        return rows
    cm = {c["name"]: c for c in CITIES}
    groups: dict = {}
    for r in rows:
        groups.setdefault(((r.event_time_bjt or "")[:10], r.event_type), []).append(r)
    R, thr, f, nb_min = (W["h7_radius_km"], W["h7_pct_thr"],
                         W["h7_factor"], W["h7_min_nb"])
    # ★ 必须先对所有城市取 base 快照，再统一施加惩罚。
    #   若边算边改，后算的城市会读到"已被打折的邻居值"，同一事件被连续打折（实测 6/838 命中）。
    snap = {id(r): r.vividness for r in rows}
    hits = []
    for grp in groups.values():
        for r in grp:
            c0 = cm.get(r.city)
            if c0 is None:
                continue
            # 满覆盖中云带是**区域**现象，不满足 H7「本地是邻域唯一亮点」的前提
            if W.get("h7_skip_mid_deck") and r.extras.get("e1_mid_deck"):
                continue
            vals = [snap[id(o)] for o in grp
                    if o is not r and o.city in cm and _dist_km(c0, cm[o.city]) <= R]
            if len(vals) < nb_min:
                continue
            p = sum(1 for v in vals if v < snap[id(r)]) / len(vals)
            if p >= thr - 1e-9:
                hits.append((r, p, len(vals)))
    for r, p, n in hits:
        r.vividness = round(snap[id(r)] * f, 3)
        r.grade = grade_of(r.vividness)
        r.extras = dict(r.extras, h7_p=round(p, 3), h7_n=n)
    n_hit = len(hits)
    if n_hit:
        print(f"[calc] H7 孤峰命中 {n_hit} 个事件（R={R:g}km p>={thr:g} ×{f:g}）", flush=True)
    return rows


def main() -> int:
    now = datetime.now(timezone.utc)
    gfs, ec, cams = load_npz("gfs"), load_npz("ecmwf"), load_npz("cams")
    if not gfs and not ec:
        print("[calc] 无云量数据源，退出", flush=True)
        return 1
    cycle_tag = "+".join(f"{n}:{d['cycle']}" for n, d in
                         [("gfs", gfs), ("ec", ec), ("cams", cams)] if d)
    print(f"[calc] cycles: {cycle_tag}", flush=True)

    rows: list[ForecastRow] = []
    city_map = {c["name"]: c for c in CITIES}
    for name, t_utc, et in upcoming_events(now):
        row = calc_event(city_map[name], et, t_utc, gfs, ec, cams, cycle_tag)
        if row:
            rows.append(row)

    rows = apply_h7(rows)

    sys.path.insert(0, str(ROOT))
    from pipeline.store import save
    save(rows, cycle_tag)
    print(f"[calc] {len(rows)} 个事件已落库", flush=True)

    for r in rows:
        if r.city == "上海":
            print(f"  样例 上海 {r.event_type} BJT {r.event_time_bjt[:16]} "
                  f"-> {r.vividness} ({r.grade}) aod={r.aod} tcc={r.tcc}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
