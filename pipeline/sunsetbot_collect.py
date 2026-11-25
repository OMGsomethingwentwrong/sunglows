"""sunsetbot_collect.py — M2-0 对照采集器：拉取 sunsetbot API 逐城指数并落库。

用法：python pipeline/sunsetbot_collect.py --slot noon|night [--max-cities N] [--dry-run]

- 40 城 × 4 事件（rise_1/set_1/rise_2/set_2）× 2 模型（EC/GFS）= 320 次/轮，1s 间隔
- API 参数格式（2026-09-21 逆向其首页 JS 实测）：
  GET /?query_id=N&intend=select_city&query_city=<URL编码>&event_date=None&event=<e>&times=None&model=<m>
  城市名必须 percent-encode，否则服务端解码失败返回 not_found
- 落库 data/compare.db 表 sunsetbot_obs，按 (sweep_tag, city, event, model) 幂等覆盖
- 我方历史值已由 store.py 落 data/index.db（forecasts 表），M2 报告按
  (city, event_time_bjt) 关联两侧
"""
import argparse
import json
import random
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import quote

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
CFG = yaml.safe_load((ROOT / "pipeline" / "config.yaml").read_text(encoding="utf-8"))
DB = ROOT / "data" / "compare.db"
API = "https://sunsetbot.top/"
BJT = timezone(timedelta(hours=8))
EVENTS = ["rise_1", "set_1", "rise_2", "set_2"]
MODELS = ["EC", "GFS"]
SPACING = 1.0  # 秒/请求，礼貌间隔

SCHEMA = """
CREATE TABLE IF NOT EXISTS sunsetbot_obs (
    sweep_tag TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    city TEXT NOT NULL,
    event TEXT NOT NULL,
    model TEXT NOT NULL,
    event_time_bjt TEXT,
    vividness REAL,
    grade_text TEXT,
    aod REAL,
    aod_text TEXT,
    cycle TEXT,
    status TEXT NOT NULL,
    raw TEXT,
    PRIMARY KEY (sweep_tag, city, event, model)
);
"""

NUM_RE = re.compile(r"^(-?\d+(?:\.\d+)?)")


def parse_num(s: str) -> float | None:
    """'0.046（微烧）' -> 0.046；'-' 或空 -> None"""
    m = NUM_RE.match((s or "").strip())
    return float(m.group(1)) if m else None


def fetch_one(city: str, event: str, model: str, timeout: int = 20) -> dict:
    """单次采集，失败重试 1 次（2026-09-22：对方服务器抖动丢过 40 个点）。"""
    params = {
        "query_id": str(random.randint(1, 9999999)),
        "intend": "select_city",
        "query_city": city,  # requests 自动 percent-encode
        "event_date": "None",
        "event": event,
        "times": "None",
        "model": model,
    }
    last_err = None
    for attempt in (1, 2):
        try:
            r = requests.get(API, params=params, timeout=timeout)
            r.raise_for_status()
            j = r.json()
            break
        except Exception as e:  # noqa: BLE001
            last_err = e
            if attempt == 1:
                time.sleep(3)
    else:
        raise last_err
    return {
        "event_time_bjt": j.get("tb_event_time") or None,
        "vividness": parse_num(j.get("tb_quality", "")),
        "grade_text": (j.get("tb_quality") or "").strip() or None,
        "aod": parse_num(j.get("tb_aod", "")),
        "aod_text": (j.get("tb_aod") or "").strip() or None,
        "cycle": j.get("display_times_str") or None,
        "status": j.get("status", "unknown"),
        "has_data": bool(j.get("display_city_name")),
        "raw": json.dumps(j, ensure_ascii=False),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--slot", required=True, choices=["morning", "noon", "evening", "night"])
    ap.add_argument("--max-cities", type=int, default=0, help="调试用：只采前 N 城")
    ap.add_argument("--dry-run", action="store_true", help="只打印不落库")
    a = ap.parse_args()

    cities = [c["name"] for c in CFG["cities"]]
    if a.max_cities:
        cities = cities[: a.max_cities]
    now_bjt = datetime.now(BJT)
    sweep_tag = f"{now_bjt:%Y%m%d}_{a.slot}"
    fetched_at = datetime.now(timezone.utc).isoformat()

    rows, n_ok, n_nodata, n_fail = [], 0, 0, 0
    for city in cities:
        for event in EVENTS:
            for model in MODELS:
                try:
                    d = fetch_one(city, event, model)
                except Exception as e:  # noqa: BLE001 单次失败不拖死整轮
                    d = {"event_time_bjt": None, "vividness": None, "grade_text": None,
                         "aod": None, "aod_text": None, "cycle": None,
                         "status": f"error:{type(e).__name__}", "has_data": False, "raw": ""}
                    n_fail += 1
                if d["status"] == "ok" and d["has_data"] and d["vividness"] is not None:
                    n_ok += 1
                elif d["status"] == "ok":
                    n_nodata += 1
                rows.append((sweep_tag, fetched_at, city, event, model,
                             d["event_time_bjt"], d["vividness"], d["grade_text"],
                             d["aod"], d["aod_text"], d["cycle"], d["status"], d["raw"]))
                if not a.dry_run:
                    time.sleep(SPACING)

    print(f"[sweep {sweep_tag}] cities={len(cities)} calls={len(rows)} "
          f"ok={n_ok} nodata={n_nodata} fail={n_fail}", flush=True)
    if a.dry_run:
        for r in rows[:8]:
            print(" ", r[2], r[3], r[4], "->", r[6], r[7], "| aod", r[8], "|", r[10], r[11], flush=True)
        return 0

    DB.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB) as conn:
        conn.executescript(SCHEMA)
        conn.executemany(
            """INSERT OR REPLACE INTO sunsetbot_obs
               (sweep_tag, fetched_at, city, event, model, event_time_bjt,
                vividness, grade_text, aod, aod_text, cycle, status, raw)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
    print(f"[sweep {sweep_tag}] 落库完成 -> {DB} ({len(rows)} rows)", flush=True)
    return 0 if n_fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
