"""store.py — 指数落库（SQLite）+ latest.json 导出（API 层只读这个）。

原则：新一轮计算失败时不得触碰旧数据（latest.json 永不断更，降级由 run_pipeline 保证）。
"""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CFG = yaml.safe_load((ROOT / "pipeline" / "config.yaml").read_text(encoding="utf-8"))
DB = ROOT / CFG["paths"]["db"]
LATEST = ROOT / "data" / "latest.json"

SCHEMA = """
CREATE TABLE IF NOT EXISTS forecasts (
    city TEXT NOT NULL,
    event_type TEXT NOT NULL,
    event_time_utc TEXT NOT NULL,
    event_time_bjt TEXT NOT NULL,
    vividness REAL NOT NULL,
    grade TEXT NOT NULL,
    aod REAL, tcc REAL, mcc REAL, lcc REAL, hcc REAL, tcwv REAL,
    sources TEXT,
    model_cycle TEXT NOT NULL,
    generated_at TEXT NOT NULL,
    PRIMARY KEY (city, event_time_utc, model_cycle)
);
CREATE INDEX IF NOT EXISTS idx_forecasts_city_time ON forecasts(city, event_time_utc);
"""


def save(rows, cycle_tag: str) -> None:
    """rows: list[calc_index.ForecastRow]（避免循环引用，只读属性）。"""
    if not rows:
        return
    DB.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(DB) as conn:
        conn.executescript(SCHEMA)
        conn.executemany(
            """INSERT OR REPLACE INTO forecasts
               (city, event_type, event_time_utc, event_time_bjt, vividness, grade,
                aod, tcc, mcc, lcc, hcc, tcwv, sources, model_cycle, generated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [(r.city, r.event_type, r.event_time_utc, r.event_time_bjt, r.vividness,
              r.grade, r.aod, r.tcc, r.mcc, r.lcc, r.hcc, r.tcwv,
              r.sources, r.model_cycle, now) for r in rows])

    # latest.json：按城市聚合最新一轮结果
    by_city: dict[str, list] = {}
    for r in sorted(rows, key=lambda x: x.event_time_utc):
        by_city.setdefault(r.city, []).append({
            "event_type": r.event_type,
            "event_time_bjt": r.event_time_bjt,
            "vividness": r.vividness,
            "grade": r.grade,
            "aod": r.aod,
            "cloud": {"tcc": r.tcc, "lcc": r.lcc, "mcc": r.mcc, "hcc": r.hcc},
        })
    payload = {
        "generated_at": now,
        "model_cycle": cycle_tag,
        "cities": by_city,
    }
    tmp = LATEST.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(LATEST)
