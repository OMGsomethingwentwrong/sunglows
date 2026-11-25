"""health.py — 数据源健康状态追踪与降级标记。

状态文件：data/health.json
规则（决策文档 M1 验收标准）：
  - 每源记录最近成功/失败时间与连续失败次数
  - 连续失败 >= STALE_AFTER 轮 → status="stale"，引擎沿用旧 NPZ 但标记降级
  - latest.json 中写入各源状态，前端可提示"数据非最新"
"""
import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HEALTH = ROOT / "data" / "health.json"
STALE_AFTER = 2  # 连续失败多少轮后标记 stale

SOURCES = ("gfs", "ecmwf", "cams")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load() -> dict:
    if HEALTH.exists():
        try:
            return json.loads(HEALTH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass
    return {s: {"status": "ok", "consecutive_failures": 0,
                "last_success": None, "last_failure": None, "last_cycle": None}
            for s in SOURCES}


def save(h: dict) -> None:
    HEALTH.parent.mkdir(parents=True, exist_ok=True)
    tmp = HEALTH.with_suffix(".tmp")
    tmp.write_text(json.dumps(h, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(HEALTH)


def mark_success(source: str, cycle: str | None = None) -> dict:
    h = load()
    s = h.setdefault(source, {})
    s.update({"status": "ok", "consecutive_failures": 0, "last_success": _now()})
    if cycle:
        s["last_cycle"] = cycle
    save(h)
    return h


def mark_failure(source: str) -> dict:
    h = load()
    s = h.setdefault(source, {})
    s["consecutive_failures"] = int(s.get("consecutive_failures", 0)) + 1
    s["last_failure"] = _now()
    if s["consecutive_failures"] >= STALE_AFTER:
        s["status"] = "stale"
    save(h)
    return h


def status_summary(h: dict | None = None) -> dict[str, str]:
    h = h or load()
    return {s: h.get(s, {}).get("status", "unknown") for s in SOURCES}
