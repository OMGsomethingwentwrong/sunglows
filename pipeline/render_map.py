"""render_map.py — SUNGLOWS 全国鲜艳度图生产链（G3）

一条命令产出全部交付物：
    python pipeline/render_map.py --date 2026-10-18
    输出 data/maps/{date}/ 下
      {src}_{sunrise|sunset}_1080.png（推送）
      web/{src}_{sunrise|sunset}_4000.png（网页，三级城市标注）
      {src}_{sunrise|sunset}.svg
      {src}_{sunrise|sunset}.pdf

设计要点
--------
1. 视觉目标：非专业读者 5 秒内 ①找到最鲜艳区域 ②判断今晚是否值得出门
   → 顶部一句结论 + 屏幕上最大的字；最高点打标记并标注城市与数值
2. 双轨：gfs（完整分层云量）/ ecmwf（总云量用 EC，垂直分配按 GFS 比例缩放）
   —— EC 无分层云量，此轨**不是独立模型**，图上会注明
3. 着色范围：全国陆地 + 近海缓冲（陆地掩膜膨胀约 0.5°）
4. 色标（与引擎 GRADES 对齐）：<0.2 透明 / 0.2-0.4 淡黄 / 0.4-1.0 橙 /
   1.0-2.0 绯红 / >=2.0 紫红；档间虚线；NaN 不着色
5. 完全可复现：不依赖网络、不依赖 matplotlib/cartopy，纯 PIL + 本地 GeoJSON
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))

import calc_grid as CG          # noqa: E402
import calc_index as CI         # noqa: E402
import save_grid as SG          # noqa: E402

# ----------------------------------------------------------------- 画布与投影
LON0, LON1 = 70.0, 140.0
LAT0, LAT1 = 3.0, 56.0
KM = math.cos(math.radians((LAT0 + LAT1) / 2))

TITLE_H_RATIO = 0.125
LEGEND_H_RATIO = 0.088     # 2026-11-18：色阶 9 档，一行放不下 → 改两行（每行 5 档）

# 出图宽度。生产仍是 1080（企微推送与 run_pipeline 依赖 `_1080.png` 文件名），
# 大画布用 --widths 覆盖，用于网页版/印刷版；宽度越大渲染越慢（2400 约 1.6s/帧）。
# 2026-10-29：360 缩略没有任何消费者（推送只用 1080），去掉省时间；
# 新增 4000 网页版，落盘到 outdir/web/ 子目录，供网页缩放查看。
WIDTHS: tuple[int, ...] = (1080, 4000)

# L2（地级市）标签上限，0=不限。东部降密度时传 150 左右。
L2_MAX = 0

# 2026-11-18 定：4 档太粗，0.4-1.0 一整片同色，0.6（出门阈值）淹没在里面。
# 实测 11-05 m_dusk 帧：0.4-1.0 一档覆盖 3763 格，其中 0.5-0.65 占 1531 格（41%）。
# 现拆成 9 档，加密集中在数据密集的低中段；1.5 以上实测只有 24 格，拆了也看不见，
# 但保留两档以备大事件日（历史上有 ≥2.0 的世纪大烧日）。
# ★ 三个原色值（#FFE9A8 / #FF9E3D / #E4322F）全部保留在新色阶里，
#   所以小程序打卡四档的色条不用改，视觉延续。
BANDS = [                    # (下界, 上界, 颜色, 档名)
    (0.20, 0.30, (255, 246, 214), "微烧"),
    (0.30, 0.40, (255, 233, 168), "中小烧"),
    (0.40, 0.50, (255, 214, 120), "中等烧"),
    (0.50, 0.65, (255, 186, 78), "中等偏上"),
    (0.65, 0.80, (255, 158, 61), "中到大烧"),
    (0.80, 1.00, (247, 116, 44), "接近大烧"),
    (1.00, 1.50, (228, 50, 47), "典型大烧"),
    (1.50, 2.00, (190, 32, 60), "大烧"),
    (2.00, 1e9, (155, 27, 74), "世纪大烧"),
]

# 只在这两条界上画虚线：0.4 是「中等烧」门槛、1.0 是「典型大烧」门槛，决策意义最强。
# 2026-11-19 反馈：9 档后 8 条界全画，斜向虚线相位又一致，整片糊成平行斜纹，
# 反而看不出色块层次。档界是辅助读值的锚点，不需要每条都画。
MAJOR_BOUNDS = (0.4, 1.0)

OCEAN = (219, 233, 245)      # 海洋：浅蓝
LAND = (247, 244, 238)       # 中国陆地：暖白
NEIGH_LAND = (232, 228, 220)  # 邻国陆地：略带灰，稍深
PROV = (208, 212, 219)       # 省界：浅灰
NEIGH = (158, 166, 179)      # 邻国国界：中灰
NAT = (108, 116, 130)        # 中国国界：深灰
CAPTXT = (86, 93, 108)       # 省会字
WORLD = ROOT / "data" / "world.json"

# 邻国国界是否绘制。
# 2026-11-13 曾置 False（只留浅灰陆地），当场验证后判定「邻国风险不大，
# 按原版保留」→ 恢复绘制。保留开关是为了将来若换标准地图服务世界版矢量时可切。
# 说明：邻国几何来自 data/world.json（DataV GeoAtlas，无审图号），其中印度/不丹
# 边界按麦线画、会穿过藏南 —— build_base 第 4 步用「中国领土填一遍 LAND」统一盖掉，
# 即国界表达以我方天地图面为准，邻国线只作背景。
DRAW_NEIGH_BORDER = True
CITY_LEVELS = ROOT / "data" / "import" / "china_cities_3level.json"
INK = (24, 28, 35)
SUB = (110, 118, 132)
NAVY = (18, 22, 30)
KEY = "sunset"
LABEL = "今晚"
DESC = ""
GEN_DATE = ""
CAPITALS = ["北京", "天津", "上海", "重庆", "石家庄", "太原", "呼和浩特", "沈阳",
            "长春", "哈尔滨", "南京", "杭州", "合肥", "福州", "南昌", "济南",
            "郑州", "武汉", "长沙", "广州", "南宁", "海口", "成都", "贵阳",
            "昆明", "拉萨", "西安", "兰州", "西宁", "银川", "乌鲁木齐", "台北",
            "香港", "澳门"]
COAST_BUF_DEG = 2.0   # 近海缓冲（度）；约 220 km，覆盖领海+毗连区+近岸专属经济区
DISPLAY_SMOOTH = 2          # 显示平滑迭代次数（约 0.4°，仅用于上色；峰值仍取原始场）


def smooth_field(a: np.ndarray, iters: int = DISPLAY_SMOOTH) -> np.ndarray:
    """NaN 感知的 3×3 均值迭代平滑。0.25° 的云场在 25 km 尺度上跳变剧烈，
    直接判档会花屏（相邻格 hcc 100→25）；平滑只影响**显示**，不改数据。"""
    if iters <= 0:
        return a
    v = np.asarray(a, dtype=float)
    ny, nx = v.shape
    for _ in range(iters):
        ok = np.isfinite(v).astype(float)
        val = np.where(ok > 0, v, 0.0)
        # ★ 用边缘复制填充，绝不能用 np.roll —— roll 是循环的，会把最北行和最南行混在一起
        pv = np.pad(val, 1, mode="edge")
        po = np.pad(ok, 1, mode="edge")
        s = np.zeros_like(val)
        c = np.zeros_like(val)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                s += pv[1 + dy:1 + dy + ny, 1 + dx:1 + dx + nx]
                c += po[1 + dy:1 + dy + ny, 1 + dx:1 + dx + nx]
        v = np.where(c > 0, s / np.maximum(c, 1), np.nan)
    return v



TIANMAP = ROOT / "data" / "import" / "tianmap_prov.geojson"


def load_geo():
    """省界/国界几何。

    只用**天地图**（自然资源部，审图号 GS(2024)0650，EPSG:4490），它含 34 个省级面
    + 独立的南海断续线图层。
    * nat 是运行时把 34 省合并出来的"整块领土"，只用于填色与掩膜。

    ★ 2026-11-13：**删掉了回退到 DataV 镜像的分支**。原来文件缺失时会静默换用
    `china_100000*.json`，那条路既没有九段线、也没有审图号，等于在无人察觉的情况下
    出一张不合规的图。合规是硬门 → 宁可不出图，也不能静默降级。
    """
    import json
    world = json.loads(WORLD.read_text(encoding="utf-8")) if WORLD.exists() else {"features": []}
    if not TIANMAP.exists():
        raise SystemExit(
            f"[geo] 缺少天地图省级数据：{TIANMAP}\n"
            "  底图唯一合规来源 = 天地图行政区划（审图号 GS(2024)0650）。\n"
            "  下载：https://cloudcenter.tianditu.gov.cn/administrativeDivision\n"
            "  （中国 → 省级 → GeoJSON），解压后放至上述路径。\n"
            "  已主动拒绝回退到 DataV 镜像——那条路没有九段线、无审图号。"
        )
    tm = json.loads(TIANMAP.read_text(encoding="utf-8"))
    provs = [f for f in tm["features"] if f["geometry"]["type"] == "MultiPolygon"]
    polys = [poly for f in provs for poly in f["geometry"]["coordinates"]]
    nat = {"features": [{"properties": {"name": "中国"},
                         "geometry": {"type": "MultiPolygon", "coordinates": polys}}]}
    return {"features": provs}, nat, world


def rings(geom):
    if geom["type"] == "Polygon":
        yield from geom["coordinates"]
    elif geom["type"] == "MultiPolygon":
        for poly in geom["coordinates"]:
            yield from poly


# 着色掩膜的最小多边形面积（平方度）。小于它的地块**不给色块**。
# 为什么需要：天地图里海南省含 **328 个岛礁多边形**（最南到 3.83°N），
# 每个岛礁本身只有几像素，但掩膜膨胀后会被放大成一圈色块，在 1080 图上呈现为
# 南海一整条橙红带 —— 视觉上等于宣称"南海上空在大烧"。
# 而我们的格点是 0.25°（≈27 km），本来就支撑不了岛礁尺度：一个格点盖住整片海域，
# 给它的分数既没有地面参照、也没有意义。**分辨率不够就不要假装能给**。
# 阈值 0.02 平方度 ≈ 0.14°×0.14°：海南岛本体约 2.9 平方度（保留），
# 单个岛礁通常 < 0.001 平方度（剔除）。
MASK_MIN_AREA_DEG2 = 0.05


def ring_area_deg2(ring) -> float:
    """球面近似下的环面积（平方度），鞋带公式。只用于筛大小，不需要高精度。"""
    s = 0.0
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i][0], ring[i][1]
        x2, y2 = ring[(i + 1) % n][0], ring[(i + 1) % n][1]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


_FONT_PATH: str | None = None


def font(size):
    # 自带开源中文字体优先：容器内没有 C:\Windows\Fonts，曾因此回退到 PIL
    # 默认字体，导致图上中文全部渲染成方框（2026-10-19 修）
    global _FONT_PATH
    if _FONT_PATH is None:
        for p in (ROOT / "assets" / "fonts" / "wqy-microhei.ttc",
                  Path("/workspace/assets/fonts/wqy-microhei.ttc"),
                  r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhl.ttc",
                  r"C:\Windows\Fonts\simhei.ttf"):
            if Path(p).exists():
                try:
                    ImageFont.truetype(str(p), size)      # 试加载，坏文件不算命中
                except Exception:                         # noqa: BLE001
                    continue
                _FONT_PATH = str(p)
                print(f"[render] 字体: {Path(p).name}", flush=True)
                break
        else:
            _FONT_PATH = ""
            print("[render] 警告: 无可用中文字体，中文将显示为方框", flush=True)
    if _FONT_PATH:
        return ImageFont.truetype(_FONT_PATH, size)
    return ImageFont.load_default()


class Canvas:
    def __init__(self, width: int):
        self.W = width
        self.title_h = int(width * TITLE_H_RATIO)
        self.legend_h = int(width * LEGEND_H_RATIO)
        span = (LON1 - LON0) * KM
        self.kx = (width - int(width * 0.05)) / span
        self.plot_h = int((LAT1 - LAT0) * self.kx)
        self.H = self.title_h + self.plot_h + self.legend_h
        self.pad = int(width * 0.025)
        self.img = Image.new("RGB", (self.W, self.H), (255, 255, 255))
        self.d = ImageDraw.Draw(self.img)

    def px(self, lon, lat):
        return (self.pad + (lon - LON0) * KM * self.kx,
                self.title_h + (LAT1 - lat) * self.kx)


def land_mask(mask_img: Image.Image, box, buf_px: int) -> Image.Image:
    """把陆地掩膜向外膨胀 buf_px 像素（近似"近海"）。用方形核迭代膨胀。"""
    arr = np.array(mask_img) > 0
    for _ in range(max(1, buf_px)):
        a = arr.copy()
        a[1:, :] |= arr[:-1, :]
        a[:-1, :] |= arr[1:, :]
        a[:, 1:] |= arr[:, :-1]
        a[:, :-1] |= arr[:, 1:]
        arr = a
    return Image.fromarray((arr * 255).astype(np.uint8))



NINE_DASH = ROOT / "data" / "nine_dash.geojson"


def draw_nine_dash(cv: "Canvas") -> int:
    """九段线图层（可插拔）。文件存在才画，返回画了几条。

    合规要求：九段线几何必须来自**自然资源部标准地图服务**（bzdt.ch.mnr.gov.cn）
    的 EPS 矢量化结果，不允许自行绘制或引用未审数据。文件缺席时这里静默跳过，
    并在图脚注明"九段线未加载"。
    """
    if not NINE_DASH.exists():
        return 0
    import json
    d = json.loads(NINE_DASH.read_text(encoding="utf-8"))
    n = 0
    feats = d.get("features", [d] if d.get("type") == "Feature" else [])
    for f in feats:
        geom = f.get("geometry", f)
        t = geom.get("type")
        lines = []
        if t == "LineString":
            lines = [geom["coordinates"]]
        elif t == "MultiLineString":
            lines = geom["coordinates"]
        elif t == "GeometryCollection":
            lines = [g["coordinates"] for g in geom["geometries"] if g.get("type") == "LineString"]
        for ln in lines:
            pts = [cv.px(x, y) for x, y in ln]
            if len(pts) > 1:
                cv.d.line(pts, fill=(60, 66, 78), width=max(2, cv.W // 620), joint="curve")
                n += 1
    return n



_WEEK = "一二三四五六日"
_LANDMASK_CACHE: dict = {}


def land_mask_grid(lat, lon) -> np.ndarray:
    """在给定网格分辨率下栅格化中国领土（row0 = 最北），用于统计"全国数据点"覆盖率。"""
    key = (float(lat[0]), float(lat[-1]), len(lat), len(lon))
    if key in _LANDMASK_CACHE:
        return _LANDMASK_CACHE[key]
    from PIL import Image as _I, ImageDraw as _D
    dlat = float(lat[1] - lat[0]); dlon = float(lon[1] - lon[0])
    latmax = float(lat[-1])
    prov, nat, _w = load_geo()
    img = _I.new("L", (len(lon), len(lat)), 0)
    d = _D.Draw(img)
    for f in prov["features"]:
        for ring in rings(f["geometry"]):
            if len(ring) > 2:
                d.polygon([((x - float(lon[0])) / dlon, (latmax - y) / dlat) for x, y in ring], fill=255)
    m = np.array(img) > 0
    flip = lat[0] < lat[-1]          # 网格纬度升序 → 图像第0行是最北，需翻转回升序
    m = m[::-1] if flip else m
    _LANDMASK_CACHE[key] = m
    return m


def source_coverage(npz_path) -> np.ndarray:
    """单源严格有效率（逐格布尔）：该格点上**所有变量、所有时效**全部有限才算"已获取"。

    用逐格布尔而非标量百分比，是为了能和其它源做**交集**（A 口径）。
    """
    z = np.load(npz_path, allow_pickle=True)
    m = land_mask_grid(z["lat"], z["lon"])
    ok = np.ones(int(m.sum()), dtype=bool)
    for k in z.files:
        if k in ("lat", "lon", "times"):
            continue
        v = z[k]
        ok &= np.isfinite(v[:, m]).all(axis=0) if v.ndim == 3 else np.isfinite(v[m])
    return ok


_COV_CACHE: dict = {}


def coverage_report(pairs: dict[str, str]) -> tuple[dict[str, tuple[str, float]], float]:
    """返回 (逐源{源: (cycle标签, 覆盖率%)}, A 口径总比例: 三源同时有效的陆地格点占比)。"""
    key = tuple(sorted(pairs.items()))
    if key in _COV_CACHE:
        return _COV_CACHE[key]
    masks: dict[str, np.ndarray | None] = {}
    for nm, cyc in pairs.items():
        try:
            masks[nm] = source_coverage(_npz(nm, cyc))
        except SystemExit:                       # 该轮该源文件缺失
            masks[nm] = None
    good = [v for v in masks.values() if v is not None]
    total = (float(np.logical_and.reduce(good).mean() * 100)
             if good and len(good) == len(masks) else 0.0)
    meta = {nm: (cycle_date(pairs[nm]), float(v.mean() * 100) if v is not None else 0.0)
            for nm, v in masks.items()}
    _COV_CACHE[key] = (meta, total)
    return meta, total


def cov_color(v: float) -> tuple[int, int, int]:
    """深底（标题条）上的覆盖率配色：全齐白、掉一点琥珀、明显缺口朱红。"""
    if v >= 99.9:
        return 232, 238, 246
    if v >= 90.0:
        return 255, 190, 90
    return 255, 120, 110


def cov_color_light(v: float) -> tuple[int, int, int]:
    """白底（脚注）上的同一套配色，保证可读。"""
    if v >= 99.9:
        return 150, 157, 168
    if v >= 90.0:
        return 196, 124, 20
    return 198, 50, 45


def _seg(cv: "Canvas", x: float, y: float, txt: str, f, fill) -> float:
    """画一段文字并返回其像素宽度（用于同行分段着色）。"""
    cv.d.text((x, y), txt, font=f, fill=fill)
    return cv.d.textlength(txt, font=f)


def cycle_date(cycle: str) -> str:
    return f"{cycle[4:6]}-{cycle[6:8]}"


def weekday_cn(d) -> str:
    return "星期" + _WEEK[d.weekday()]


def _bbox_ok(ring, pad=3.0):
    lo = [p[0] for p in ring]; la = [p[1] for p in ring]
    return not (max(lo) < LON0 - pad or min(lo) > LON1 + pad
                or max(la) < LAT0 - pad or min(la) > LAT1 + pad)


def build_base(cv: Canvas, prov, nat, world):
    """海洋铺底 → 世界陆地填充 → 邻国国界（不含省界）→ 中国省界 → 中国国界。"""
    d = cv.d
    # 1) 海洋
    d.rectangle([cv.pad, cv.title_h, cv.W - cv.pad, cv.title_h + cv.plot_h], fill=OCEAN)
    # 2) 邻国陆地（稍深色）
    for f in world.get("features", []):
        if f["properties"].get("name") == "China":
            continue
        for ring in rings(f["geometry"]):
            if len(ring) < 3 or not _bbox_ok(ring):
                continue
            d.polygon([cv.px(x, y) for x, y in ring], fill=NEIGH_LAND)
    # 3) 邻国国界 —— ★ 2026-11-13 起默认不画（DRAW_NEIGH_BORDER=False）
    #    原因：邻国几何来自 DataV 世界数据，无审图号，且实测按麦克马洪线画印度/不丹边界、
    #    图幅内还混有 Siachen Glacier（印巴争议区）与 2 个空名要素。表达他国国界属于
    #    必须按标准地图绘制的内容 → 我们不具备该数据条件，就不表达。
    #    邻国只保留浅灰陆地色块作背景，不承担任何界线含义。
    if DRAW_NEIGH_BORDER:
        for f in world.get("features", []):
            if f["properties"].get("name") == "China":
                continue
            for ring in rings(f["geometry"]):
                if len(ring) < 3 or not _bbox_ok(ring):
                    continue
                d.line([cv.px(x, y) for x, y in ring] + [cv.px(*ring[0])],
                       fill=NEIGH, width=max(1, cv.W // 1100), joint="curve")
    # 4) ★ 中国领土填一遍 LAND：把"穿进我国境内的邻国线"全部盖掉
    #    （NE 数据的印度/不丹边界按麦线画，会从藏南穿过；实测不丹 36%、蒙古 31% 的边界
    #      采样点落在我国领土内 —— 绝不能让这些线留在图上）
    for f in prov["features"]:
        for ring in rings(f["geometry"]):
            if len(ring) > 2:
                d.polygon([cv.px(x, y) for x, y in ring], fill=LAND)
    for f in nat["features"]:
        for ring in rings(f["geometry"]):
            if len(ring) > 2:
                d.polygon([cv.px(x, y) for x, y in ring], fill=LAND)
    # 5) 中国省界
    for f in prov["features"]:
        for ring in rings(f["geometry"]):
            if len(ring) > 2:
                d.line([cv.px(x, y) for x, y in ring] + [cv.px(*ring[0])],
                       fill=PROV, width=max(1, cv.W // 1500), joint="curve")
    # 5) 统一裁剪到绘图矩形：陆地/海洋/界线都不得越出图幅（口径一致）
    white = (255, 255, 255)
    d.rectangle([0, 0, cv.W, cv.title_h], fill=white)
    d.rectangle([0, cv.title_h + cv.plot_h, cv.W, cv.H], fill=white)
    d.rectangle([0, 0, cv.pad - 1, cv.H], fill=white)
    d.rectangle([cv.W - cv.pad, 0, cv.W, cv.H], fill=white)


_BASE: dict = {}


def border_layer(cv: Canvas, prov) -> Image.Image:
    """国界 + 海岸线的**位图**轮廓（省界并集的边缘）。

    为什么不画矢量：天地图只给省级面、没有国家级线；而相邻省边界的顶点并不严格一致，
    边去重不可行（实测唯一段占 62%，全是数字化差异）。用掩膜腐蚀取边缘，宽度可控、
    且与省界矢量线不会打架。
    """
    m = Image.new("L", (cv.W, cv.H), 0)
    d = ImageDraw.Draw(m)
    dots: list[tuple[float, float]] = []
    for f in prov["features"]:
        for ring in rings(f["geometry"]):
            if len(ring) <= 2:
                continue
            xs = [p[0] for p in ring]
            ys = [p[1] for p in ring]
            if (max(xs) - min(xs)) * (max(ys) - min(ys)) < 0.01:
                # 小礁盘（南海诸岛 229 个）：描边会在 25km 网格上糊成一片灰方块，
                # 改画 3px 圆点，既保合规又不影响读数
                dots.append(cv.px(sum(xs) / len(xs), sum(ys) / len(ys)))
                continue
            d.polygon([cv.px(x, y) for x, y in ring], fill=255)
    inner = m.filter(ImageFilter.MinFilter(5))
    edge = ImageChops.subtract(m, inner).point(lambda v: 255 if v > 0 else 0)
    edge = edge.filter(ImageFilter.MaxFilter(3))          # 加粗到约 2~3 px
    out = Image.new("RGBA", (cv.W, cv.H), (0, 0, 0, 0))
    out.paste(Image.new("RGBA", (cv.W, cv.H), NAT + (255,)), (0, 0), edge)
    dd = ImageDraw.Draw(out)
    for cx, cy in dots:
        dd.ellipse([cx - 1.5, cy - 1.5, cx + 1.5, cy + 1.5], fill=NAT + (255,))
    return out


def get_base(W: int, prov, nat, world):
    """底图与帧无关 → 按尺寸缓存，32 张图只需构建 2 次。返回 (底色图, 国界层)。"""
    if W not in _BASE:
        cv = Canvas(W)
        build_base(cv, prov, nat, world)
        _BASE[W] = (cv.img, border_layer(cv, prov))
    return _BASE[W]


# 降密度时强制保留的地级市（经济/旅游重要，摄影师真会去的地方）。
# 不写进来的城市不是"不重要"，只是排不上号——抽稀后由最远点采样决定去留。
L2_MUST_KEEP = {
    "苏州", "无锡", "常州", "南通", "徐州", "温州", "绍兴", "嘉兴", "金华", "台州",
    "东莞", "佛山", "珠海", "中山", "惠州", "汕头", "湛江",
    "青岛", "烟台", "潍坊", "临沂", "淄博", "威海", "济宁", "泰安",
    "洛阳", "开封", "南阳", "宜昌", "襄阳", "十堰", "岳阳", "株洲", "张家界",
    "九江", "赣州", "景德镇", "芜湖", "黄山", "唐山", "保定", "廊坊", "承德",
    "大同", "包头", "鄂尔多斯", "呼伦贝尔", "柳州", "桂林", "北海",
    "绵阳", "宜宾", "乐山", "遵义", "大理", "丽江", "西双版纳", "延安", "榆林",
    "敦煌", "酒泉", "张掖", "天水", "喀什", "伊犁", "阿勒泰", "库尔勒",
    "延边", "牡丹江", "佳木斯", "齐齐哈尔", "丹东", "锦州", "营口",
}


def thin_points(points: list[dict], n_keep: int, must: set[str]) -> list[dict]:
    """最远点采样抽稀：在保持空间均匀的前提下砍到 n_keep 个。

    为什么不用"距离阈值过滤"：那会让密集区**整片**被剔除（每个点都有近邻），
    东部一个城市都剩不下。最远点采样是"先必留 + 每次选离已选集合最远的"，
    既能砍掉一半、又能保证留下的还是均匀铺开的。
    """
    if n_keep <= 0 or len(points) <= n_keep:
        return points

    def d2(a, b):
        return (abs(a["lon"] - b["lon"]) * 0.87) ** 2 + (a["lat"] - b["lat"]) ** 2

    kept = [p for p in points if p["name"] in must]
    rest = [p for p in points if p["name"] not in must]
    while len(kept) < n_keep and rest:
        best_i, best_v = 0, -1.0
        for i, c in enumerate(rest):
            v = min((d2(c, k) for k in kept), default=0.0)
            if v > best_v:
                best_v, best_i = v, i
        kept.append(rest.pop(best_i))
    return kept


def draw_cities_3level(cv: Canvas, l2_max: int = 0) -> dict:
    """三级城市标注：直辖市/省会 → 地级市 → 县级市，字号与颜色分三档。

    数据来自 data/import/china_cities_3level.json（734 点，DataV 行政区划中心点）。
    与 config.yaml 的 40 城无关——那份是 SSB 真值口径，这份纯粹是图上给人定位用的。

    排版原则：
      · **全部点都画**（点很小，不占地方），标签按等级优先抢位
      · L1 必然要画上；L2 尽量；L3 放不下就丢弃（密度客观限制，硬塞只会糊成一团）
      · 返回各级实际标注数，用于日志核对——不然"看起来少了"没法归因
    """
    if not l2_max:
        l2_max = L2_MAX
    data = _cities_3level()
    if not data["L1"]:
        draw_capitals(cv)                     # 数据文件缺失时退回旧行为
        return {}

    # 只有大画布才上三级：1080 宽时地级市点间距只有 10~15px，标上去必糊，
    # 所以生产图（1080）保持只标 L1，三级标注专供网页/印刷的大图。
    levels = ("L1",) if cv.W < 1600 else ("L1", "L2", "L3")
    # (字号比例, 点半径比例, 文字色, 点色)
    style = {"L1": (0.0096, 0.0021, (44, 54, 74), (44, 54, 74)),
             "L2": (0.0052, 0.0015, (88, 98, 118), (88, 98, 118)),
             "L3": (0.0040, 0.0011, (128, 136, 152), (128, 136, 152))}
    # ★ 字号/点径在 3000 定标后**封顶**：如果字号跟画布同比放大，那放大画布对
    #   标签重叠毫无帮助（点距和字宽同比例增长）。封顶后 4000/5000 宽才会真正
    #   把密度降下来——点距按实际宽度算，字不跟着变。
    REF_W = 3000
    w_font = min(cv.W, REF_W)

    # 县级市只在"附近没有上级城市"的地方出场（补空白的作用），
    # 否则长三角/珠三角会被几百个县级市名字糊死——实测一版之后加的这条。
    def sparse_enough(c, lim=0.55):
        for u in data["L1"] + data["L2"]:
            if abs(c["lon"] - u["lon"]) * 0.87 + abs(c["lat"] - u["lat"]) < lim:
                return False
        return True

    ov = Image.new("RGBA", (cv.W, cv.H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)

    # ---- 1) 先画全部点：L3 → L2 → L1，保证大等级的点压在更上层 ----
    for lv in reversed(levels):
        fsr, rr, _tc, dc = style[lv]
        r = max(1.0, w_font * rr)
        if l2_max and lv != "L1":
            # 降密度模式：二三级点退到背景层。否则 500 个点撒在图上像芝麻，
            # 比带名字时更乱 —— 字少了、点还一样多，视觉重心就跑偏了。
            r *= 0.72
            dc = tuple(int(255 - (255 - v) * 0.42) for v in dc)
        for c in data[lv]:
            x, y = cv.px(c["lon"], c["lat"])
            if not (cv.pad - 2 <= x <= cv.W - cv.pad + 2):
                continue
            if not (cv.title_h <= y <= cv.title_h + cv.plot_h):
                continue
            d.ellipse([x - r, y - r, x + r, y + r], fill=dc + (215,),
                      outline=(255, 255, 255, 200), width=max(1, int(w_font * 0.0006)))

    # ---- 2) 再抢标签：L1 先占位，L2 次之，L3 最后 ----
    placed: list[tuple[float, float, float, float]] = []
    counts: dict[str, int] = {}
    for lv in levels:
        fsr, rr, tc, _dc = style[lv]
        fs = max(7, int(w_font * fsr))
        f = font(fs)
        r = w_font * rr
        got = 0
        src_items = data[lv]
        if lv == "L2" and l2_max:
            # 只抽稀**标签**；点仍然全部画，所以「没有名字」的城市位置上仍有圆点
            src_items = thin_points(src_items, l2_max, L2_MUST_KEEP)
        items = sorted(src_items, key=lambda c: -c["lat"])     # 自北向南，重叠时往下让
        for c in items:
            if lv == "L3" and not sparse_enough(c):
                continue
            x, y = cv.px(c["lon"], c["lat"])
            if not (cv.pad <= x <= cv.W - cv.pad):
                continue
            tw = d.textlength(c["name"], font=f)
            th = fs * 1.05
            hit = None
            # 只允许贴点标注：偏移超过约 2 个半径就放弃。
            # 东部点间距 24~39px、标签要 45px，硬往外推只会压到邻居头上 ——
            # 宁可这个城市"只有点没有名"，也好过整片糊成文字墙。
            for mul in (1.0, 1.45):
                gap = r * mul + fs * 0.22
                for tx, ty in ((x + gap, y - th / 2), (x - gap - tw, y - th / 2),
                               (x - tw / 2, y - gap - th), (x - tw / 2, y + gap),
                               (x + gap, y - gap - th), (x - gap - tw, y - gap - th),
                               (x + gap, y + gap), (x - gap - tw, y + gap)):
                    if not (cv.pad <= tx and tx + tw <= cv.W - cv.pad
                            and cv.title_h <= ty and ty + th <= cv.title_h + cv.plot_h):
                        continue
                    box = (tx, ty, tx + tw, ty + th)
                    if not any(not (box[2] < p[0] or box[0] > p[2]
                                    or box[3] < p[1] or box[1] > p[3]) for p in placed):
                        hit = (tx, ty, box)
                        break
                if hit:
                    break
            if not hit:
                continue                       # L3 丢标签是预期行为，点还在
            placed.append(hit[2])
            got += 1
            d.text((hit[0], hit[1]), c["name"], font=f, fill=tc + (232,),
                   stroke_width=max(1, int(w_font * 0.0009)),
                   stroke_fill=(255, 255, 255, 210))
        counts[lv] = got
    cv.img.paste(ov, (0, 0), ov)
    return counts


_CITIES_3L: dict | None = None


def _cities_3level() -> dict:
    global _CITIES_3L
    if _CITIES_3L is None:
        try:
            d = json.loads(CITY_LEVELS.read_text(encoding="utf-8"))
            _CITIES_3L = {"L1": d.get("L1") or [], "L2": d.get("L2") or [],
                          "L3": d.get("L3") or []}
        except (OSError, ValueError):
            _CITIES_3L = {"L1": [], "L2": [], "L3": []}
    return _CITIES_3L


def draw_capitals(cv: Canvas):
    """省会 + 直辖市标注：细体、半透明、白描边；带简单避让，避免互相压字。"""
    if cv.W < 520:            # 小图字号会碎成噪点，直接不标
        return
    ov = Image.new("RGBA", (cv.W, cv.H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    fs = int(cv.W * 0.0138)
    f = font(fs)
    r = max(1, int(cv.W * 0.0022))
    gap = fs * 1.25
    placed = []
    items = [c for c in CI.CITIES if c["name"] in CAPITALS]
    items.sort(key=lambda c: -c["lat"])          # 自北向南放，重叠时下移
    for c in items:
        x, y = cv.px(c["lon"], c["lat"])
        if not (cv.pad <= x <= cv.W - cv.pad):
            continue
        tx, ty = x + r * 2.2, y - fs * 0.62
        for _ in range(4):
            box = (tx, ty, tx + d.textlength(c["name"], font=f), ty + fs)
            hit = any(not (box[2] < p[0] or box[0] > p[2] or box[3] < p[1] or box[1] > p[3])
                      for p in placed)
            if not hit:
                break
            ty += gap
        placed.append(box)
        d.ellipse([x - r, y - r, x + r, y + r], fill=CAPTXT + (120,))
        d.text((tx, ty), c["name"], font=f, fill=CAPTXT + (150,),
               stroke_width=max(1, cv.W // 1000), stroke_fill=(255, 255, 255, 135))
    cv.img.paste(ov, (0, 0), ov)


def colorize(vivid: np.ndarray, lat: np.ndarray, lon: np.ndarray,
             cv: Canvas) -> Image.Image:
    """格点场 → 绘图区大小的 RGBA（含虚线档界）。

    ★ 顺序很关键：**先把 vivid 插值到绘图分辨率，再判档**。
      反过来（先在 0.25° 判档再放大）会让档界呈块状锯齿，视觉上碎成条带（实测踩过）。

    ★★ 2026-10-19 修复（重要）：原实现是「整幅 resize 到绘图区」，
      但绘图区纬度范围是 3–56°、数据只到 55°，等于把 52° 拉成 53°，
      色层整体**系统性偏北**（3°N 无偏移，40°N ≈ +0.74°，55°N ≈ +0.96°≈107km）。
      实测证据：内蒙橙带 IoU 在零偏移 0.151、在 dy=+0.75° 跳到 0.404。
      现改为**逐像素反投影 + 双线性采样**（像素中心 → 经纬度 → 数据索引），
      与海岸线/城市标注共用同一套 px() 公式，从根上消除两套坐标系。
    """
    pw = cv.W - 2 * cv.pad
    ph = cv.plot_h
    v = np.asarray(vivid, dtype=np.float32)
    lat1d = np.asarray(lat, dtype=np.float64)
    lon1d = np.asarray(lon, dtype=np.float64)
    lat1d = lat1d[:, 0] if lat1d.ndim == 2 else lat1d
    lon1d = lon1d[0, :] if lon1d.ndim == 2 else lon1d

    # 像素中心反投影：col/row 是绘图区内像素下标，中心在 +0.5
    lon_pix = LON0 + (np.arange(pw) + 0.5) / (KM * cv.kx)
    lat_pix = LAT1 - (np.arange(ph) + 0.5) / cv.kx

    dlon = float(lon1d[1] - lon1d[0])
    dlat = float(lat1d[1] - lat1d[0])
    fj = np.clip((lon_pix - lon1d[0]) / dlon, 0, len(lon1d) - 1)
    fi = np.clip((lat_pix - lat1d[0]) / dlat, 0, len(lat1d) - 1)
    j0 = np.floor(fj).astype(np.int32)
    i0 = np.floor(fi).astype(np.int32)
    j1 = np.minimum(j0 + 1, len(lon1d) - 1)
    i1 = np.minimum(i0 + 1, len(lat1d) - 1)
    tx = (fj - j0)[None, :].astype(np.float32)
    ty = (fi - i0)[:, None].astype(np.float32)
    I0 = i0[:, None]
    I1 = i1[:, None]

    ok = np.isfinite(v)
    vs = np.where(ok, v, 0.0).astype(np.float32)
    wt = ok.astype(np.float32)
    w00 = wt[I0, j0] * (1 - tx) * (1 - ty)
    w01 = wt[I0, j1] * tx * (1 - ty)
    w10 = wt[I1, j0] * (1 - tx) * ty
    w11 = wt[I1, j1] * tx * ty
    wsum = w00 + w01 + w10 + w11
    vbig = (vs[I0, j0] * w00 + vs[I0, j1] * w01
            + vs[I1, j0] * w10 + vs[I1, j1] * w11) / np.maximum(wsum, 1e-6)
    # 权重不足一半视为无数据（不留半透明的假色）
    vbig = np.where(wsum > 0.5, vbig, np.nan)

    band = np.full(vbig.shape, -1, dtype=np.int8)
    for i, (lo, hi, *_rest) in enumerate(BANDS):
        band = np.where((vbig >= lo) & (vbig < hi), i, band)

    rgba = np.zeros((ph, pw, 4), dtype=np.uint8)
    for i, (_lo, _hi, col, _name) in enumerate(BANDS):
        m = band == i
        rgba[m] = (*col, 255)
    out = rgba.copy()

    # 档界虚线：只画 MAJOR_BOUNDS 里的几条（按值判定，不按档序号）
    edge = np.zeros((ph, pw), dtype=bool)
    vf = np.isfinite(vbig)
    for t in MAJOR_BOUNDS:
        edge[:, 1:] |= (((vbig[:, 1:] >= t) != (vbig[:, :-1] >= t))
                        & vf[:, 1:] & vf[:, :-1])
        edge[1:, :] |= (((vbig[1:, :] >= t) != (vbig[:-1, :] >= t))
                        & vf[1:, :] & vf[:-1, :])
    yy, xx = np.mgrid[0:ph, 0:pw]
    dash = ((xx + yy) // max(4, cv.W // 150)) % 2 == 0
    em = edge & dash
    out[em] = (105, 95, 88, 255)   # 比原来淡：线是辅助，不该盖过色块
    return Image.fromarray(out, mode="RGBA")



def pick_headline(vivid, lat, lon, cities):
    """最高点 + 最近城市，生成一句给非专业读者的结论。"""
    if not np.isfinite(vivid).any():
        return None
    i, j = np.unravel_index(np.nanargmax(vivid), vivid.shape)
    v = float(vivid[i, j])
    la = float(np.asarray(lat)[i, j] if np.asarray(lat).ndim == 2 else np.asarray(lat)[i])
    lo = float(np.asarray(lon)[i, j] if np.asarray(lon).ndim == 2 else np.asarray(lon)[j])
    best, bd = None, 1e9
    for c in cities:
        dy = (c["lat"] - la) * 111.0
        dx = (c["lon"] - lo) * 111.0 * math.cos(math.radians(la))
        dd = math.hypot(dx, dy)
        if dd < bd:
            bd, best = dd, c
    if v >= 2.0:
        verdict = "世纪大烧级别，值得出门"
    elif v >= 1.0:
        verdict = "有机会看到明显火烧云，值得出门"
    elif v >= 0.4:
        verdict = "局部有机会，值得留意"
    else:
        verdict = "整体平淡，建议就近观望"
    return dict(v=v, lat=la, lon=lo, city=best["name"], dist=bd, verdict=verdict)


def grade_name(v):
    return CI.grade_of(v)


def render(src: str, frame: str, date_str: str, outdir: Path,
           prov, nat, world, data) -> dict:
    date_utc = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    r = CG.calc_grid(data, data["lat2d"], data["lon2d"], frame, date_utc)
    vivid = r["vivid"]
    disp = smooth_field(vivid)
    # ★ 标题必须与"图上能看到的"一致：用显示场取峰值；
    #   同时保留原始场峰值作为副标题，避免丢掉真实的极端点（两者常不同）。
    hl = pick_headline(disp, data["lat2d"], data["lon2d"], CI.CITIES)
    hl_raw = pick_headline(vivid, data["lat2d"], data["lon2d"], CI.CITIES)
    if hl and hl_raw:
        hl["raw_city"], hl["raw_v"] = hl_raw["city"], hl_raw["v"]

    outdir.mkdir(parents=True, exist_ok=True)
    files = []
    for W in WIDTHS:
        cv = Canvas(W)
        base_img, border_img = get_base(W, prov, nat, world)
        cv.img.paste(base_img, (0, 0))
        cv.d = ImageDraw.Draw(cv.img)
        # 2026-10-29 试过用原始场（不平滑）：档界会碎成 0.25° 的雪花斑，
        # 那不是"更精细"，是把格点插值噪声当细节暴露了。平滑压的是噪声、不是真实结构，
        # 所以保留。DISPLAY_SMOOTH 见文件头，改小可让档界更硬（1=轻微，0=完全不平滑）。
        col = colorize(smooth_field(vivid), data["lat2d"], data["lon2d"], cv)

        # 陆地 + 近海掩膜：把画到图上的所有陆地填色，再膨胀
        # ★ 2026-11-13：跳过面积 < MASK_MIN_AREA_DEG2 的岛礁（海南 328 个多边形），
        #   否则南海会被一圈圈膨胀色块铺成橙红带，视觉上等于宣称"南海上空大烧"。
        mimg = Image.new("L", (cv.W - 2 * cv.pad, cv.plot_h), 0)
        md = ImageDraw.Draw(mimg)
        skipped = 0
        for f in prov["features"]:
            for ring in rings(f["geometry"]):
                if len(ring) <= 2:
                    continue
                if ring_area_deg2(ring) < MASK_MIN_AREA_DEG2:
                    skipped += 1
                    continue
                pts = [(cv.px(x, y)[0] - cv.pad, cv.px(x, y)[1] - cv.title_h)
                       for x, y in ring]
                md.polygon(pts, fill=255)
        if skipped:
            print(f"[mask] 跳过 {skipped} 个小地块（< {MASK_MIN_AREA_DEG2} 平方度，多为南海岛礁）",
                  flush=True)
        buf = max(1, int(COAST_BUF_DEG * cv.kx))
        mm = land_mask(mimg, None, buf).resize((cv.W - 2 * cv.pad, cv.plot_h), Image.NEAREST)
        mm3 = mm.convert("L")
        col.putalpha(Image.composite(col.getchannel("A"), Image.new("L", col.size, 0), mm3))
        cv.img.paste(col, (cv.pad, cv.title_h), col)

        # 边界：色块会盖住底图线条 → 必须把「国界+海岸线」位图贴在最上层
        # ★ 2026-11-13 修：九段线原来画在 paste(border_img) 之前，被整张边界位图覆盖，
        #   数据是对的（108–123°E / 3.4–24.7°N）但图上一条都看不见。
        #   顺序改为：先贴边界位图 → 再画九段线 → 最后标城市。
        cv.img.paste(border_img, (0, 0), border_img)
        n_dash = draw_nine_dash(cv)
        city_cnt = draw_cities_3level(cv)
        if n_dash:
            print(f"[nineline] 九段线 {n_dash} 段", flush=True)
        if city_cnt:
            print(f"[cities] {W}px 标注 {city_cnt}", flush=True)

        # ---- 顶部信息条：只留「日期（星期） 日出/日落」，比例信息由脚注承担 ----
        cv.d.rectangle([0, 0, cv.W, cv.title_h], fill=NAVY)
        wk = weekday_cn(datetime.strptime(date_str, "%Y-%m-%d"))
        ev_cn = "日出" if frame == "sunrise" else "日落"
        head = f"{date_str}（{wk}）"
        # 事件配色：日落=黄（呼应淡黄/琥珀档），日出=橙（呼应橙色档）；日期用暖白过渡
        EV_COLOR = {"sunset": (255, 214, 120), "sunrise": (255, 166, 88)}
        ev_col = EV_COLOR.get(frame, (255, 214, 120))
        head_col = (234, 238, 246)

        gap = int(W * 0.013)
        fs_big = int(W * 0.058)
        while fs_big > int(W * 0.020):
            fb = font(fs_big)
            tw = (cv.d.textlength(head, font=fb) + gap
                  + cv.d.textlength(ev_cn, font=fb))
            if tw + int(W * 0.035) <= cv.W - 2 * cv.pad:
                break
            fs_big -= max(1, int(W * 0.002))
        base = int(cv.title_h * 0.70)
        fb = font(fs_big)
        cv.d.text((cv.pad, base), head, font=fb, fill=head_col, anchor="ls")
        x_ev = cv.pad + cv.d.textlength(head, font=fb) + gap
        cv.d.text((x_ev, base), ev_cn, font=fb, fill=ev_col, anchor="ls")

        # ---- 图例（9 档两行，每行 5 档；单行会在 1080 宽上与审图号相撞）----
        LEGEND_PER_ROW = 5
        COL_W = int(W * 0.155)
        ly0 = cv.title_h + cv.plot_h + int(cv.legend_h * 0.10)
        row_h = int(cv.legend_h * 0.42)
        lf = font(int(W * 0.017))
        sw = int(W * 0.030)
        for i, (lo, hi, col_, name) in enumerate(BANDS):
            # ★ 变量名绝不能用 r：本函数上文的 r 是 colorize() 的返回值（含 valid 字段），
            #   覆盖它会让下面 r["valid"] 报 TypeError: 'int' object is not subscriptable。
            #   2026-11-18 踩过，渲染 rc=1 且 stderr 被吞，排查了半小时。
            row_i, col_i = divmod(i, LEGEND_PER_ROW)
            x = cv.pad + col_i * COL_W
            ly = ly0 + row_i * row_h
            cv.d.rectangle([x, ly, x + sw, ly + sw * 0.56], fill=col_)
            txt = f"≥{lo:g}" if hi > 1e8 else f"{lo:g}-{hi:g}"
            cv.d.text((x + sw + int(W * 0.008), ly + int(sw * 0.30)),
                      txt, font=lf, fill=INK, anchor="lm")
        # 图脚说明（数据源 cycle/覆盖率/平滑参数/底图来源）不印在图上（2026-10-29 定）：
        # 颜色档位已经由图例表达，其余信息放网页侧文案，图上只留「哪一帧」这一个必要信息。
        # ★ 例外：审图号是《地图管理条例》的法定标注，必须印。数据源为天地图行政区划
        #   （国家基础地理信息中心），审图号 GS(2024)0650，九段线即取自该数据。
        audit = "审图号：GS(2024)0650"
        cv.d.text((cv.W - cv.pad, ly0 + row_h + int(sw * 0.30)), audit,
                  font=font(int(W * 0.0145)), fill=INK, anchor="rm")

        # 大画布单独落到 web/ 子目录：网页版与推送版物理隔离，互不干扰
        wdir = outdir / "web" if W >= 2000 else outdir
        wdir.mkdir(parents=True, exist_ok=True)
        p = wdir / f"{src}_{KEY}_{W}.png"
        cv.img.save(p)
        files.append(p)

        if W == WIDTHS[0]:
            # SVG：底图与色块以位图嵌入，文字留矢量（保证可缩放阅读）
            buf = io.BytesIO()
            cv.img.save(buf, format="PNG")
            b64 = base64.b64encode(buf.getvalue()).decode()
            svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{cv.W}" '
                   f'height="{cv.H}" viewBox="0 0 {cv.W} {cv.H}">'
                   f'<image href="data:image/png;base64,{b64}" width="{cv.W}" '
                   f'height="{cv.H}"/></svg>')
            ps = outdir / f"{src}_{KEY}.svg"
            ps.write_text(svg, encoding="utf-8")
            files.append(ps)
            pv = outdir / f"{src}_{KEY}.pdf"
            cv.img.save(pv, "PDF", resolution=150.0)
            files.append(pv)

    return {"files": files, "hl": hl,
            # vivid/valid 回传给 main() 用于落库，避免为存档再算一遍
            "vivid": vivid, "valid": r["valid"],
            # 输入因子（事件时刻）→ 存进快照，供换公式历史重跑
            "factors": r.get("factors"),
            "stats": {"valid": float(np.isfinite(vivid).mean()),
                      "p90": float(np.nanpercentile(vivid, 90)),
                      "max": float(np.nanmax(vivid))}}


def _npz(prefix: str, cycle: str | None = None):
    fs = sorted((ROOT / "data" / "extract_grid").glob(f"{prefix}_{cycle or '*'}.npz"))
    if not fs:
        raise SystemExit(f"缺少 extract_grid/{prefix}_{cycle or '*'}.npz")
    return fs[-1]


def load_data(src: str, cycle: str, cams_cycle: str) -> dict:
    z = np.load(_npz(src, cycle), allow_pickle=True)
    g = {k: z[k] for k in z.keys() if k not in ("lat", "lon", "times")}
    times = [datetime.fromisoformat(str(t)).replace(tzinfo=timezone.utc) for t in z["times"]]
    LAT, LON = z["lat"], z["lon"]
    LON2, LAT2 = np.meshgrid(LON, LAT)

    zg = np.load(_npz("gfs", cycle), allow_pickle=True)
    gg = {k: zg[k] for k in zg.keys() if k not in ("lat", "lon", "times")}
    gts = [datetime.fromisoformat(str(t)).replace(tzinfo=timezone.utc) for t in zg["times"]]

    base = {"times": gts, "gfs": {"times": gts, **gg}, "lat2d": LAT2, "lon2d": LON2}

    zc = np.load(_npz("cams", cams_cycle), allow_pickle=True)
    cc = {k: zc[k] for k in zc.keys() if k not in ("lat", "lon", "times")}
    cts = [datetime.fromisoformat(str(t)).replace(tzinfo=timezone.utc) for t in zc["times"]]
    base["cams"] = {"times": cts, **cc}

    if src == "gfs":
        return base

    # EC 约束轨：总云量用 EC，分层云量按 GFS 垂直分配比例 × EC_tcc
    ze = np.load(_npz("ecmwf", cycle), allow_pickle=True)
    ec_tcc = ze["tcc"]
    ets = [datetime.fromisoformat(str(t)).replace(tzinfo=timezone.utc) for t in ze["times"]]
    # ★ 2026-11-03 修复：预报扩到 5 天后 EC 只到 114h（39 时次）、GFS 到 120h（41 时次），
    #   两者长度不再相同。原来直接 `ec_tcc / g_tcc` 会 broadcast 失败 →
    #   EC 轨整条崩掉，而 --source both 的循环是「帧在外、源在内」，于是只出完 gfs 第 1 帧
    #   就 rc=1，地图从 10-30 起每天只剩一张 t_dawn。
    #   按时间戳把 GFS 裁剪到 EC 的时次上，保证一一对应（EC 的 39 个时刻是 GFS 41 个的子集）。
    g_pos = {t: i for i, t in enumerate(gts)}
    keep = [(i, t) for i, t in enumerate(ets) if t in g_pos]
    if len(keep) != len(ets):                    # 极端情况下 EC 有 GFS 没有的时刻
        ec_tcc = ec_tcc[[i for i, _ in keep]]
        ets = [t for _, t in keep]
    gidx = [g_pos[t] for t in ets]
    g_sel = {k: np.asarray(v, dtype=float)[gidx] for k, v in gg.items()}
    ratio = np.where(g_sel["tcc"] > 1.0, ec_tcc / np.maximum(g_sel["tcc"], 1e-6), 1.0)
    ratio = np.clip(ratio, 0.0, 3.0)
    layers = {k: np.clip(g_sel[k] * ratio, 0.0, 100.0)
              for k in ("mcc", "lcc", "hcc")}
    base["gfs"] = {"times": ets,                 # 用 EC 的时次，因为 tcc 来自 EC
                   **{k: v for k, v in g_sel.items() if k not in ("tcc", "mcc", "lcc", "hcc")},
                   "tcc": ec_tcc, **layers}
    return base


# (key, 中文标签, 事件类型, 事件UTC日期相对今天的天数, GFS/EC cycle)
# (key, 中文标签, 事件类型, 事件日相对 today 的天数, 用哪轮预报)
#   今晨：事件已发生（今天日出 ≈ 昨日 22:30Z），只能用 T-1 12Z 的预报
#   今晚 / 明晨 / 明晚：均由 T 00Z 覆盖（+10h / +22.5h / +34h）
#   ⚠ 旧版把「今晨」写成 -1、「明晨」写成 0，两者标签都错了一天，已修正
DAILY = [
    ("t_dawn", "今晨", "sunrise", 0, "prev12"),
    ("t_dusk", "今晚", "sunset",  0, "main"),
    ("m_dawn", "明晨", "sunrise", 1, "main"),
    ("m_dusk", "明晚", "sunset",  1, "main"),
    # 2026-10-29 起扩到 5 天（10 帧）。为什么停在 T+4：
    #   09 轮 main 固定落在 D-1 12Z（日志连查 4 天确认），T+4 日落 lead=118h，
    #   GFS 3h 步长区到 120h 刚好够，EC 只到 114h → **09 轮第 10 帧 EC 轨缺数据**（已拍板接受）。
    #   再往后 GFS 步长掉到 12h，插值到日出日落误差 ±6h，没有业务意义。
    ("d2_dawn", "后晨", "sunrise", 2, "main"),
    ("d2_dusk", "后晚", "sunset",  2, "main"),
    ("d3_dawn", "3日晨", "sunrise", 3, "main"),
    ("d3_dusk", "3日晚", "sunset",  3, "main"),
    ("d4_dawn", "4日晨", "sunrise", 4, "main"),
    ("d4_dusk", "4日晚", "sunset",  4, "main"),
]
CAMS_CYCLE = "prev12"          # CAMS 走 T-1 12Z（与今晨同轮），必要时 --cams-cycle 覆盖


def main() -> int:
    global COAST_BUF_DEG, KEY, LABEL, DESC, GEN_DATE, WIDTHS, L2_MAX
    ap = argparse.ArgumentParser()
    ap.add_argument("--today", default="2026-10-18", help="归属日（生成日）")
    ap.add_argument("--source", choices=["gfs", "ecmwf", "both"], default="both")
    ap.add_argument("--coast-buf", type=float, default=COAST_BUF_DEG)
    ap.add_argument("--only", default=None,
                    help="只出某一帧（t_dawn / t_dusk / m_dawn / m_dusk），用于试版")
    ap.add_argument("--cams-cycle", default=None, help="覆盖 CAMS 轮次，如 2026101712")
    ap.add_argument("--main-cycle", default=None,
                    help="覆盖主轮（默认 today 00Z）；早于 12:00 时该轮尚未发布，须由调用方指定")
    ap.add_argument("--prev-cycle", default=None, help="覆盖「今晨」用的前轮（默认 T-1 12Z）")
    ap.add_argument("--out", default=None)
    ap.add_argument("--l2-max", type=int, default=0,
                    help="地级市标签上限（0=不限）。150 左右可让东部明显降密度，点仍全部保留")
    ap.add_argument("--widths", default=None,
                    help="覆盖出图宽度，逗号分隔（如 3000 或 3000,360）。"
                         "默认 1080,360——企微推送依赖 _1080.png 文件名，不要随意改默认值")
    ap.add_argument("--grid-out", default=None,
                    help="格点快照目录（默认 data/grid_index）")
    ap.add_argument("--no-save-grid", dest="save_grid", action="store_false",
                    help="关闭格点落库（默认开启）")
    ap.add_argument("--no-save-factors", dest="save_factors", action="store_false",
                    help="只存结果层，不存输入因子（默认连因子一起存，供历史重跑）")
    args = ap.parse_args()

    COAST_BUF_DEG = args.coast_buf
    if args.widths:
        WIDTHS = tuple(int(x) for x in args.widths.replace(" ", "").split(",") if x)
    L2_MAX = args.l2_max
    print(f"画布宽度：{WIDTHS}　L2 上限：{L2_MAX or '不限'}", flush=True)
    today = datetime.strptime(args.today, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    outdir = Path(args.out) if args.out else ROOT / "data" / "maps" / args.today
    prov, nat, world = load_geo()
    srcs = ["gfs", "ecmwf"] if args.source == "both" else [args.source]

    # 轮次由 today 推导：主轮 = T 00Z，前轮 = (T-1) 12Z
    CYC = {"main": args.main_cycle or f"{today:%Y%m%d}00",
           "prev12": args.prev_cycle or f"{(today - timedelta(days=1)):%Y%m%d}12"}
    cams_cycle = args.cams_cycle or CYC[CAMS_CYCLE]
    print(f"轮次：主轮={CYC['main']} 前轮={CYC['prev12']} CAMS={cams_cycle}", flush=True)

    # 落库用：gfs 主轨每帧的结果 + 该帧实际用的 cycle（4 帧分属 2 个 cycle）
    snapshots: dict[str, "SG.Snapshot"] = {}
    frame_cycles: dict[str, str] = {}
    grid_lat = grid_lon = None

    for key, label, ev_type, dd, cyc_tag in DAILY:
        if args.only and key != args.only:
            continue
        cycle = CYC[cyc_tag]
        ev_date = today + timedelta(days=dd)
        date_str = ev_date.strftime("%Y-%m-%d")
        KEY, LABEL = key, label
        DESC = f"{date_str} {'日出' if ev_type == 'sunrise' else '日落'}（事件日 UTC）"
        GEN_DATE = args.today
        meta, total_cov = coverage_report(
            {"gfs": cycle, "ecmwf": cycle, "cams": cams_cycle})
        data = load_data("gfs", cycle, cams_cycle)
        data["meta"], data["total_cov"] = meta, total_cov
        if grid_lat is None:
            grid_lat = np.asarray(data["lat2d"])[:, 0].copy()
            grid_lon = np.asarray(data["lon2d"])[0, :].copy()
        for src in srcs:
            if src == "ecmwf":
                data = load_data("ecmwf", cycle, cams_cycle)
                data["meta"], data["total_cov"] = meta, total_cov
            info = render(src, ev_type, date_str, outdir, prov, nat, world, data)
            v = info["stats"]
            print(f"[{label}/{src}] 事件日 {date_str} cycle={cycle} 覆盖={total_cov:.1f}% "
                  f"P90={v['p90']:.3f} max={v['max']:.2f} → {len(info['files'])} 文件",
                  flush=True)
            if src == "gfs":
                snapshots[key] = SG.Snapshot(
                    info["vivid"], info["valid"],
                    info.get("factors") if args.save_factors else None)
                frame_cycles[key] = cycle

    if args.save_grid and grid_lat is not None:
        gdir = Path(args.grid_out) if args.grid_out else ROOT / "data" / "grid_index"
        SG.save_snapshot(
            gdir, args.today, CYC["main"], snapshots, grid_lat, grid_lon,
            {"frame_cycles": frame_cycles, "cams_cycle": cams_cycle,
             "trace": "gfs",
             "save_factors": bool(args.save_factors),
             # ★ 格点轨不跑 H7（G0 决定 4A，格点上邻域语义未标定）。
             #   calc_index.W 的 h7_enable 只作用于城市点位，不能照抄到这里，
             #   否则历史快照会被误读成"图上含 H7"。
             "engine": {"v41_enable": CI.W.get("v41_enable"), "h7_enable": False}},
        )

    print(f"输出目录：{outdir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
