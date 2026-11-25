"""run_pipeline.py — M1 总调度入口（Windows 任务计划每天 4 轮调用本脚本）。

流程：
  1. 逐源下载（gfs / ecmwf / cams），单源失败不拖死整轮
  2. 下载成功的源重新 extract（--force 重建 NPZ）
  3. health 记账：成功清零、失败累加，连续 2 轮失败标记 stale
  4. calc_index 引擎计算 + 落库（始终用各源最新可用 NPZ，天然降级）
  5. latest.json 附加数据源健康块（计算失败时旧文件原样保留，永不断更）
  6. 清理过期 raw（默认 7 天）与 extract（默认 14 天）

故障注入（验收测试用）：SUNGLOWS_DISABLE=gfs,cams 强制指定源本轮失败。
单实例锁：上一轮未结束（锁未释放且 <2h）则本轮直接退出。
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PIPE = ROOT / "pipeline"
CFG = yaml.safe_load((PIPE / "config.yaml").read_text(encoding="utf-8"))
PY = sys.executable
LOCK = ROOT / "data" / "pipeline.lock"
LOGDIR = ROOT / CFG["paths"]["logs"]

SOURCES = {
    "gfs":   {"script": "download_gfs.py",  "timeout": 900},
    # EC 实测 ~90s/step × 17 step ≈ 26min；S3 503 限流缠斗时会显著拉长，给 60min
    "ecmwf": {"script": "download_ec.py",   "timeout": 3600},
    "cams":  {"script": "download_cams.py", "timeout": 1500},
}

sys.path.insert(0, str(PIPE))
import health  # noqa: E402

LOG_FP = None


def log(msg: str) -> None:
    line = f"[{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%SZ')}] {msg}"
    print(line, flush=True)
    if LOG_FP:
        LOG_FP.write(line + "\n")
        LOG_FP.flush()


def run_step(args: list[str], timeout: int, n_tail: int = 1) -> tuple[bool, str]:
    """跑子脚本，返回 (是否成功, 末 n_tail 行输出)。超时/非零退出码都算失败。"""
    try:
        p = subprocess.run([PY] + args, cwd=ROOT, capture_output=True,
                           text=True, encoding="utf-8", errors="replace",
                           timeout=timeout)
        tail = " | ".join((p.stdout.strip().splitlines() or [""])[-n_tail:])
        if p.returncode != 0:
            # 失败时保留 stdout 末 12 行 + stderr 末 3 行，避免诊断信息被吞
            out_lines = p.stdout.strip().splitlines()[-12:]
            err_tail = (p.stderr.strip().splitlines() or [""])[-1][:200]
            detail = " | ".join(x.strip() for x in out_lines if x.strip())[:800]
            return False, f"exit={p.returncode} stderr:{err_tail} stdout_tail:{detail}"
        return True, tail[:400]
    except subprocess.TimeoutExpired:
        return False, f"timeout>{timeout}s"
    except Exception as e:  # noqa: BLE001
        return False, f"launch error: {e}"


def acquire_lock() -> bool:
    if LOCK.exists():
        try:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(
                LOCK.read_text().strip()).replace(tzinfo=timezone.utc)
            if age < timedelta(hours=2):
                return False
        except Exception:  # noqa: BLE001 锁文件损坏视为 stale
            pass
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    LOCK.write_text(datetime.now(timezone.utc).isoformat())
    return True


def cleanup(days_raw: int, days_extract: int) -> None:
    now = datetime.now(timezone.utc)
    for folder, days, pat in [(CFG["paths"]["raw"], days_raw, "*"),
                              (CFG["paths"]["extract"], days_extract, "*.npz")]:
        d = ROOT / folder
        if not d.exists():
            continue
        n = 0
        for f in d.rglob(pat):
            if f.is_file():
                age = now - datetime.fromtimestamp(f.stat().st_mtime, timezone.utc)
                if age > timedelta(days=days):
                    f.unlink(missing_ok=True)
                    n += 1
        if n:
            log(f"清理 {folder}: 删除 {n} 个超过 {days} 天的文件")


def attach_health_to_latest() -> None:
    """把数据源健康块写进 latest.json（不改动 cities 数据）。"""
    latest = ROOT / "data" / "latest.json"
    if not latest.exists():
        return
    try:
        payload = json.loads(latest.read_text(encoding="utf-8"))
        payload["source_health"] = health.status_summary()
        payload["source_detail"] = {
            s: {"last_cycle": v.get("last_cycle"), "last_success": v.get("last_success")}
            for s, v in health.load().items()}
        tmp = latest.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(latest)
    except (json.JSONDecodeError, OSError) as e:
        log(f"[warn] latest.json 健康块写入失败（旧文件保留）: {e}")


def main() -> int:
    global LOG_FP
    LOGDIR.mkdir(parents=True, exist_ok=True)
    LOG_FP = open(LOGDIR / f"pipeline_{datetime.now(timezone.utc):%Y%m%d}.log",
                  "a", encoding="utf-8")

    if not acquire_lock():
        # ★ 2026-11-13 修：原来 return 0，shell 侧认为成功 → 继续归档/渲染/推送。
        # 实测后果：15:30 轮还在下载 EC（16:12 才完），16:01 另一个实例被锁挡住后
        # 照样跑了 render，用还没更新的数据出图并推送。
        # 返回 75（EX_TEMPFAIL）让 shell 侧识别为「跳过本轮」，后续步骤一律不做。
        log("上一轮仍在运行（锁未释放），本轮退出")
        return 75
    try:
        disabled = {s.strip() for s in os.environ.get("SUNGLOWS_DISABLE", "").split(",") if s.strip()}
        if disabled:
            log(f"⚠️ 故障注入模式：强制失败源 = {sorted(disabled)}")

        log("===== 管线开始 =====")
        # 1+2+3：下载 -> 提取 -> 健康记账
        for src, meta in SOURCES.items():
            if src in disabled:
                log(f"[{src}] 故障注入，标记失败")
                health.mark_failure(src)
                continue
            ok, tail = run_step([f"pipeline/{meta['script']}"], meta["timeout"])
            if not ok:
                log(f"[{src}] 下载失败: {tail}")
                health.mark_failure(src)
                continue
            log(f"[{src}] 下载完成: {tail}")
            # 2026-11-13 改：去掉 --force，改成「缺才抽」。
            # 原因：时效扩到 41 时次后，刚下载完的 GRIB 不在页缓存，--force 全量重提
            # 41×16 变量稳定顶到超时（11-12、11-13 连续两天 timeout>1200s → gfs 标 stale
            # → calc_index 用旧 npz 入库）。而 render_round 之后会自己抽一遍（47s，因为
            # 文件已被热身过），等于同一份格点抽两次、第一次必挂。
            # 同一 cycle 的 GRIB 不会变，npz 一旦生成即最终版，所以缺才抽是安全的。
            # 超时同时放宽到 1800s：首次抽取（磁盘冷读）仍是最慢的一次路径。
            ok2, tail2 = run_step(["pipeline/extract.py", "--source", src], 1800)
            if not ok2:
                log(f"[{src}] 提取失败: {tail2}")
                health.mark_failure(src)
                continue
            # 从 extract 输出推断 cycle（最新 NPZ 文件名）
            npzs = sorted((ROOT / CFG["paths"]["extract"]).glob(f"{src}_*.npz"))
            cycle = npzs[-1].stem.split("_", 1)[1] if npzs else None
            health.mark_success(src, cycle)
            log(f"[{src}] 提取完成 cycle={cycle}")

        log(f"数据源状态: {health.status_summary()}")

        # 4：引擎计算（用各源最新可用 NPZ；某源 stale 时自动沿用旧数据降级）
        ok, tail = run_step(["pipeline/calc_index.py"], 600, n_tail=3)
        if ok:
            log(f"计算落库完成: {tail}")
            attach_health_to_latest()
        else:
            log(f"[warn] 引擎计算失败，latest.json 保留上一轮结果: {tail}")

        # 5：清理
        cleanup(int(CFG.get("retention_days", 7)), int(CFG.get("extract_retention_days", 14)))
        log("===== 管线结束 =====")
        return 0
    finally:
        LOCK.unlink(missing_ok=True)
        if LOG_FP:
            LOG_FP.close()


if __name__ == "__main__":
    sys.exit(main())
