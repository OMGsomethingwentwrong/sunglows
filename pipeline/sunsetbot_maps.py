"""sunsetbot_maps.py — 每日归档 sunsetbot 分区地图并拼接全国大图。

流程：
1. 遍历 模型(EC/GFS) x 区域(6) x 事件(rise_1/set_1/rise_2/set_2) 调地图 API，
   有图则下载小图到 data/sunsetbot_maps/{运行日}/raw/（幂等，已存在跳过）。
2. 按 (模型, 事件) 分组拼接大图：
   - GFS：西北/西南/东北/中东/南海（有则拼，缺则跳过）
   - EC：中东/日本（sunsetbot 的 EC 只有这两块，2026-09-17 实测）
3. 写 manifest.json：每组合状态/cycle/是否陈旧，缺图不静默。
4. 清理 30 天前的归档。

标定（2026-09-17 像素级实测，全部方格像素 equirectangular）：
- 所有图 plot 区统一 y 125-1201（高 1076px）；y≈1295-1319 的横线是色标框，勿当图框底。
- 各区域 x 框与经纬范围见 REGIONS。

用法：python pipeline/sunsetbot_maps.py [--date YYYYMMDD]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFont

# 反爬对策（2026-09-19）：sunsetbot 静态图片走阿里云 WAF，裸 python-requests 的
# TLS 指纹在 Linux 容器内会被 567 拦截（PC/宿主机 curl 正常）。curl_cffi 模拟
# 浏览器指纹可过；PC 上未装 curl_cffi 时回退普通 requests。
try:
    from curl_cffi import requests as cffi_requests
    session = cffi_requests.Session(impersonate="chrome")
except ImportError:
    session = requests.Session()

ROOT = Path(__file__).resolve().parent.parent
ARCHIVE = ROOT / "data" / "sunsetbot_maps"
RETENTION_DAYS = 30

BJT = timezone(timedelta(hours=8))
API = "https://sunsetbot.top/map/"
API_LEGACY = "https://sunsetbot.top/api/query"      # 改版前的地址，404 时自动跳过
_STAT = {"ok": 0, "not_found": 0, "http5xx": 0, "legacy404": 0, "exc": 0}
IMG_BASE = "https://sunsetbot.top"

MODELS = ["GFS", "EC"]
EVENTS = ["rise_1", "set_1", "rise_2", "set_2"]
EVENT_CN = {"rise": "朝霞", "set": "晚霞"}

# 区域: (plot框(x0,x1), lon0, lon1, lat0)  plot y 统一 125-1201，lat1 由比例尺推
REGIONS = {
    "西北": {"box": (283, 2166, 125, 1201), "lon0": 72.0, "ppd": 1883 / 28, "lat0": 34.0},
    "西南": {"box": (263, 2011, 125, 1201), "lon0": 76.0, "ppd": 1748 / 26, "lat0": 20.0},
    "东北": {"box": (259, 1980, 125, 1201), "lon0": 112.0, "ppd": 1721 / 24, "lat0": 37.0},
    "中东": {"box": (155, 1188, 125, 1201), "lon0": 100.0, "ppd": 1033 / 24, "lat0": 17.0},
    "南海": {"box": (141, 1083, 125, 1201), "lon0": 107.0, "ppd": 942 / 14, "lat0": 2.0},
    "日本": {"box": (243, 1856, 125, 1201), "lon0": 124.0, "ppd": 1613 / 21, "lat0": 31.0},
}
# 中文字体候选：NAS 容器读共享目录副本（/workspace/fonts），PC 读本机 Windows 字体
FONT_PATHS = ["/workspace/fonts/msyh.ttc", "C:/Windows/Fonts/msyh.ttc"]

# 各区域地理范围（由 box+ppd 推导，运行时计算）

# 拼图分组与贴入顺序（后贴覆盖先贴，重叠区同源渲染天然无缝）
MERGE_GROUPS = {
    "GFS": ["西北", "西南", "东北", "中东", "南海"],
    "EC": ["中东", "日本"],
}
SCALE = 50.0          # 画布 px/度
M_L, M_T, M_R, M_B = 90, 110, 40, 220

session.headers.update({"User-Agent": "Mozilla/5.0", "X-Requested-With": "XMLHttpRequest"})


def geo_of(region: str) -> dict:
    r = REGIONS[region]
    x0, x1, y0, y1 = r["box"]
    lon1 = r["lon0"] + (x1 - x0) / r["ppd"]
    lat1 = r["lat0"] + (y1 - y0) / r["ppd"]
    return {"lon0": r["lon0"], "lon1": lon1, "lat0": r["lat0"], "lat1": lat1,
            "box": r["box"]}


def query_map(model: str, region: str, event: str) -> tuple[str, str]:
    """返回 (status, img_url)。status: ok / not_found / error

    端点容错（2026-10-19 实测）：现行地址 `/map/` 偶发 **500**（约 1/25 请求），必须重试；
    旧地址 `/api/query` 已 404（SSB 改版），仅作兜底保留，若他日恢复可自动接上。
    """
    params = {"intend": "select_region", "region": region, "event": event,
              "model": model, "query_id": "1"}
    hdrs = {"Referer": "https://sunsetbot.top/map/"}
    for i, base in enumerate((API, API_LEGACY)):
        for attempt in range(2 if i == 0 else 1):
            try:
                r = session.get(base, params=params, headers=hdrs, timeout=20)
                if r.status_code >= 500:
                    _STAT["http5xx"] += 1
                    if attempt == 0:
                        time.sleep(0.8)
                    continue
                if r.status_code == 404:
                    _STAT["legacy404"] += 1
                    break                      # 该地址已下线，换下一个
                d = r.json()
                src = d.get("map_img_src") or ""
                if d.get("status") == "ok" and src and "default_map" not in src:
                    _STAT["ok"] += 1
                    return "ok", IMG_BASE + src
                _STAT["not_found"] += 1
                return "not_found", ""
            except Exception:                  # noqa: BLE001
                _STAT["exc"] += 1
                time.sleep(0.5)
    return "error", ""


def download(url: str, out: Path, retries: int = 2) -> bool:
    if out.exists() and out.stat().st_size > 10000:
        return True
    for attempt in range(1, retries + 2):
        try:
            r = session.get(url, timeout=60)
            if r.status_code == 200 and len(r.content) > 10000:
                tmp = out.with_suffix(".tmp")
                tmp.write_bytes(r.content)
                tmp.replace(out)
                return True
        except Exception:  # noqa: BLE001  requests/curl_cffi 异常体系不同，重试逻辑一视同仁
            pass
        time.sleep(3 * attempt)
    return False


def merge_group(model: str, event: str, files: dict[str, Path], out: Path,
                event_date: str) -> bool:
    """files: {区域: 图片路径}。按地理范围拼成一张大图。缺色标参考图时跳过。"""
    avail = [r for r in MERGE_GROUPS[model] if r in files]
    if not avail:
        return False
    geos = {r: geo_of(r) for r in avail}
    lon_min = min(g["lon0"] for g in geos.values())
    lon_max = max(g["lon1"] for g in geos.values())
    lat_min = min(g["lat0"] for g in geos.values())
    lat_max = max(g["lat1"] for g in geos.values())

    W = int(M_L + (lon_max - lon_min) * SCALE + M_R)
    H = int(M_T + (lat_max - lat_min) * SCALE + M_B)
    canvas = Image.new("RGB", (W, H), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)

    def X(lon): return M_L + (lon - lon_min) * SCALE
    def Y(lat): return M_T + (lat_max - lat) * SCALE

    # 1) 虚线经纬网格（2°）垫底
    for lon in range(int(lon_min), int(lon_max) + 1, 2):
        x = X(lon)
        for y in range(int(Y(lat_max)), int(Y(lat_min)), 8):
            draw.line([(x, y), (x, y + 3)], fill=(185, 185, 185), width=1)
    lat = lat_min + (2 - lat_min % 2)
    while lat <= lat_max:
        y = Y(lat)
        for x in range(int(X(lon_min)), int(X(lon_max)), 8):
            draw.line([(x, y), (x + 3, y)], fill=(185, 185, 185), width=1)
        lat += 2

    # 2) 逐图仿射配准贴入
    for name in avail:
        g = geos[name]
        img = Image.open(files[name]).convert("RGB")
        x0, x1, y0, y1 = g["box"]
        plot = img.crop((x0 + 1, y0 + 1, x1, y1))
        tx0, tx1 = int(round(X(g["lon0"]))), int(round(X(g["lon1"])))
        ty0, ty1 = int(round(Y(g["lat1"]))), int(round(Y(g["lat0"])))
        plot = plot.resize((tx1 - tx0, ty1 - ty0), Image.LANCZOS)
        canvas.paste(plot, (tx0, ty0))

    # 3) 外框 + 刻度
    draw.rectangle([X(lon_min), Y(lat_max), X(lon_max), Y(lat_min)],
                   outline=(0, 0, 0), width=2)
    font_path = next((p for p in FONT_PATHS if Path(p).exists()), None)
    try:
        f_tick = ImageFont.truetype(font_path, 22) if font_path else ImageFont.load_default()
        f_title = ImageFont.truetype(font_path, 40) if font_path else ImageFont.load_default()
    except OSError:
        f_tick = f_title = ImageFont.load_default()
    for lon in range(int(lon_min) + 2, int(lon_max), 4):
        draw.text((X(lon), Y(lat_min) + 8), str(lon), fill=(60, 60, 60),
                  font=f_tick, anchor="ma")
    lat = lat_min + (4 - lat_min % 2)
    while lat < lat_max:
        draw.text((X(lon_min) - 10, Y(lat)), str(int(lat)), fill=(60, 60, 60),
                  font=f_tick, anchor="rm")
        lat += 4

    # 4) 标题
    kind = "rise" if event.startswith("rise") else "set"
    d = f"{event_date[:4]}-{event_date[4:6]}-{event_date[6:]}"
    draw.text((W / 2, 30), f"{d} {EVENT_CN[kind]} 火烧云鲜艳程度指数分布（{model}）",
              fill=(0, 0, 0), font=f_title, anchor="ma")

    # 5) 色标：取第一个可用区域的色标条（相对坐标，各图通用）
    ref = Image.open(files[avail[0]]).convert("RGB")
    w0 = ref.width
    cbar = ref.crop((int(0.11 * w0), 1258, int(0.83 * w0), 1345))
    canvas.paste(cbar, (int(W / 2 - cbar.width / 2), H - M_B + 70))

    tmp = out.with_suffix(".tmp.png")
    canvas.save(tmp)
    tmp.replace(out)
    return True


def cleanup() -> None:
    cutoff = datetime.now(BJT).date() - timedelta(days=RETENTION_DAYS)
    for d in ARCHIVE.iterdir():
        if d.is_dir() and re.fullmatch(r"\d{8}", d.name):
            if datetime.strptime(d.name, "%Y%m%d").date() < cutoff:
                for f in sorted(d.rglob("*"), reverse=True):
                    if f.is_file():
                        f.unlink()
                    elif f.is_dir():
                        f.rmdir()
                d.rmdir()
                print(f"[cleanup] 删除过期归档 {d.name}", flush=True)


# ---------------------------------------------------------------- 静默探针
# 2026-11-18：SSB 连续三天 48 组合全 not_found（站点活着、接口正常、参数与页面
# 逐项一致），判断是对方停更而不是我们请求出错。全量抓 48 次只是白等 3-5 分钟，
# 改成先探 2 个组合：没图就静默退出，恢复了再全量抓并推企微提醒。
PROBE_STATE = ROOT / "data" / "ssb_probe.json"


def probe_alive() -> tuple[bool, str]:
    """只问 2 个组合，判断对方是否还有图产出。"""
    for region, event in (("中东", "set_1"), ("东北", "rise_1")):
        st, _ = query_map("GFS", region, event)
        if st == "ok":
            return True, f"{region}/{event}"
    return False, ""


def read_probe_state() -> dict:
    try:
        return json.loads(PROBE_STATE.read_text(encoding="utf-8"))
    except Exception:                      # noqa: BLE001 状态文件缺失/损坏都当首次
        return {}


def write_probe_state(d: dict) -> None:
    PROBE_STATE.parent.mkdir(parents=True, exist_ok=True)
    PROBE_STATE.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def notify_wecom(text: str) -> bool:
    """恢复提醒。webhook 只在 NAS 的 secrets 里，PC 上跑到这里直接返回 False。"""
    try:
        url = (ROOT / "secrets" / "wecom_webhook").read_text(encoding="utf-8").strip()
    except OSError:
        return False
    if not url:
        return False
    try:
        r = requests.post(url, json={"msgtype": "markdown",
                                     "markdown": {"content": text}}, timeout=15)
        return r.json().get("errcode") == 0
    except Exception:                      # noqa: BLE001
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=datetime.now(BJT).strftime("%Y%m%d"),
                    help="归档日期（默认今天，北京时间）")
    args = ap.parse_args()
    # --- 静默探针（2026-11-18）：没图就直接退出，不下载、不推送 ---
    ok, hit = probe_alive()
    prev = read_probe_state()
    was_ok = bool(prev.get("ok"))
    today_s = datetime.now(BJT).strftime("%Y-%m-%d")
    stamp = datetime.now(BJT).isoformat(timespec="seconds")

    if not ok:
        since = prev.get("since") or today_s
        write_probe_state({"ok": False, "since": since, "checked_at": stamp,
                           "last_ok_at": prev.get("last_ok_at", "")})
        print(f"[probe] SSB 无图（自 {since} 起），静默退出：未下载、未推送", flush=True)
        return 0

    if not was_ok:
        gap = ""
        if prev.get("since"):
            try:
                d0 = datetime.strptime(prev["since"], "%Y-%m-%d").date()
                gap = f"，中断 {(datetime.now(BJT).date() - d0).days} 天"
            except ValueError:
                pass
        sent = notify_wecom(
            f"**SSB 地图恢复**{gap}\n命中组合：{hit}\n已自动开始全量抓取，"
            f"抓完随下一轮播报带图。")
        print(f"[probe] SSB 恢复（{hit}）提醒{'已发' if sent else '未发'}，继续全量抓取",
              flush=True)

    write_probe_state({"ok": True, "since": "", "checked_at": stamp,
                       "last_ok_at": today_s})
    _STAT.update({k: 0 for k in _STAT})     # 探针的请求不计入全量统计

    day = args.date
    day_dir = ARCHIVE / day
    raw_dir = day_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    manifest: dict = {"run_at": datetime.now(BJT).isoformat(timespec="seconds"),
                      "combos": {}, "merged": []}

    # 1) 全组合抓取
    for model in MODELS:
        for region in REGIONS:
            for event in EVENTS:
                status, url = query_map(model, region, event)
                key = f"{model}/{region}/{event}"
                entry: dict = {"status": status}
                if status == "ok":
                    fn = url.split("/")[-1]
                    out = raw_dir / fn
                    ok = download(url, out)
                    entry["file"] = fn if ok else ""
                    entry["status"] = "ok" if ok else "download_fail"
                    m = re.search(r"_(\d{10})z\.jpg$", fn)
                    if m:
                        entry["cycle"] = m.group(1) + "z"
                        entry["stale"] = m.group(1)[:8] < day
                    print(f"[fetch] {key} -> {entry['status']} {fn}", flush=True)
                else:
                    print(f"[fetch] {key} -> {status}", flush=True)
                manifest["combos"][key] = entry

    # 2) 按 (模型, 事件) 拼图
    for model in MODELS:
        for event in EVENTS:
            files: dict[str, Path] = {}
            event_date = day
            for region in MERGE_GROUPS[model]:
                e = manifest["combos"].get(f"{model}/{region}/{event}", {})
                if e.get("status") == "ok" and e.get("file"):
                    files[region] = raw_dir / e["file"]
                    m2 = re.match(rf"{model}_.+?_(\d{{8}})_", e["file"])
                    if m2:
                        event_date = m2.group(1)
            if not files:
                continue
            kind = "rise" if event.startswith("rise") else "set"
            out = day_dir / f"merged_{model}_{event_date}_{kind}.png"
            if merge_group(model, event, files, out, event_date):
                manifest["merged"].append({"model": model, "event": event,
                                           "file": out.name,
                                           "regions": list(files.keys())})
                print(f"[merge] {out.name} <- {list(files.keys())}", flush=True)

    # 3) manifest + 清理
    (day_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    cleanup()
    n_ok = sum(1 for e in manifest["combos"].values() if e["status"] == "ok")
    print(f"[done] 小图 {n_ok}/{len(manifest['combos'])}，大图 {len(manifest['merged'])} 张",
          flush=True)
    # 端点健康：ok/not_found/5xx/404/exc 分开记，避免「服务端抖动」被误判成「我方故障」
    print(f"[endpoint] ok={_STAT['ok']} not_found={_STAT['not_found']} "
          f"http5xx={_STAT['http5xx']} legacy404={_STAT['legacy404']} exc={_STAT['exc']}",
          flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
