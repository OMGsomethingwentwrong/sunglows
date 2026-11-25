"""全国鲜艳度图 · 每日轮（容器内执行）

顺序：补三源全网格 NPZ → 出 4 帧 × 2 轨（PNG 1080/360 + SVG + PDF）→ 企微推图。

设计要点
- 「今天」一律按**北京时间**判定；轮次按 BJT 日期推导：
  主轮 = T 00Z（覆盖今晚 / 明晨 / 明晚），前轮 = (T-1) 12Z（覆盖今晨，事件已发生）
- 单源抽取失败**不中断**：缺的那源覆盖率会掉下来，图上自动标色，比静默跳过更诚实
- 任何一步都不改生产库（index.db）与 config，纯只读 + 写 data/maps

用法（容器内）：python pipeline/render_round.py [--push] [--date YYYY-MM-DD]
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GRID = ROOT / "data" / "extract_grid"


def _secrets_dirs() -> list[Path]:
    """凭据目录候选。外部位置同样由 SUNGLOWS_EXTRA_DATA 指定。"""
    dirs = [ROOT / "secrets"]
    extra = os.environ.get("SUNGLOWS_EXTRA_DATA")
    if extra:
        dirs.append(Path(extra) / "secrets")
    return dirs


def _data_dirs(sub: str) -> list[Path]:
    """某个数据子目录的候选位置。

    项目内目录优先；外部位置由环境变量 SUNGLOWS_EXTRA_DATA 指定
    （把数据放在另一块盘或网络挂载上时用），不写死任何本机路径。
    """
    dirs = [ROOT / "data" / sub]
    extra = os.environ.get("SUNGLOWS_EXTRA_DATA")
    if extra:
        dirs.append(Path(extra) / sub)
    return dirs
ARCHIVE = ROOT / "data" / "factor_archive"
BJT = timezone(timedelta(hours=8))


def log(msg: str) -> None:
    print(f"[{datetime.now(BJT):%H:%M:%S}] {msg}", flush=True)


def run(args: list[str], tag: str, timeout: float | None = None) -> bool:
    t0 = time.time()
    try:
        r = subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        log(f"  {tag} 超时 {timeout:.0f}s，已终止（不影响已出的图）")
        return False
    tail = [ln for ln in (r.stdout or "").strip().splitlines() if ln.strip()]
    msg = tail[-1] if tail else ""
    if not msg:
        err = [ln for ln in (r.stderr or "").strip().splitlines() if ln.strip()]
        msg = err[-1] if err else ""
    log(f"  {tag} rc={r.returncode} {time.time() - t0:.0f}s {msg[:140]}")
    if r.returncode != 0:
        # 失败时必须把 stderr 也吐进日志：stdout 的最后一行通常只是进度信息
        # （比如 "[cities] 1080px 标注 ..."），真正的异常在 stderr 里。
        # 只打 rc 不打原因，等于把排查线索扔了（2026-11-18 踩过）。
        err = [ln for ln in (r.stderr or "").strip().splitlines() if ln.strip()]
        for ln in err[-8:]:
            log(f"    ! {ln[:200]}")
    return r.returncode == 0


def raw_ok(cycle: str, kind: str = "gfs", need: int = 12) -> bool:
    """该轮次的原始文件是否齐（够出图）。NAS 与本地两处任一满足即可。"""
    pref = "gfs" if kind == "gfs" else "ec"
    for base in _data_dirs(f"raw/{kind}"):
        if base.exists() and len(list(base.glob(f"{pref}_{cycle}_*.grib2"))) >= need:
            return True
    return False


def pick_cams(day: datetime) -> str:
    """CAMS 只有 AOD 单文件、发布更慢 → 单独挑「最新已存在」的那轮，避免整张图崩。

    ★ 2026-11-03 修复：原来只查 raw 里的 `cams_{c}_*.grib`，会选中「有 grib 但没抽成 npz」
    的轮次（如 11-01 选了 00Z，而 extract_grid 里只有 12Z 的 npz），
    渲染时 `_npz("cams", ...)` 直接 SystemExit，整轮 rc=1 只出一帧。
    改为**优先用已抽取的 npz**，没有再退回查 raw。
    """
    cands = [day.strftime("%Y%m%d") + "00",
             (day - timedelta(days=1)).strftime("%Y%m%d") + "18",
             (day - timedelta(days=1)).strftime("%Y%m%d") + "12",
             (day - timedelta(days=1)).strftime("%Y%m%d") + "00"]
    for c in cands:                                    # 第一优先：已抽好的 npz
        for base in _data_dirs("extract_grid"):
            if base.exists() and (base / f"cams_{c}.npz").exists():
                return c
    for c in cands:                                    # 第二优先：raw GRIB
        for base in _data_dirs("raw/cams"):
            if base.exists() and list(base.glob(f"cams_{c}_*.grib")):
                return c
    return cands[2]


def pick_cycle(day: datetime, need_ec: bool = True) -> str:
    """挑「最新且 GFS+EC 都齐」的轮次（新→旧：D00 → D-1 18Z → D-1 12Z → D-1 00Z）。

    为什么不能写死 D00：09:00 那轮跑时 GFS 00Z 还没发布（约 UTC 04:00 = BJT 12:00）。
    为什么要 EC：EC 每天只有 00/12Z 两轮且延迟更大，只按 GFS 挑会撞上「EC 缺该轮」，
    覆盖率直接归零、图也出不来（实测 2026-10-19 08:07 就是这个坑）。
    """
    cands = [day.strftime("%Y%m%d") + "00",
             (day - timedelta(days=1)).strftime("%Y%m%d") + "18",
             (day - timedelta(days=1)).strftime("%Y%m%d") + "12",
             (day - timedelta(days=1)).strftime("%Y%m%d") + "00"]
    for c in cands:
        if raw_ok(c, "gfs") and (not need_ec or raw_ok(c, "ecmwf", need=10)):
            return c
    for c in cands:
        if raw_ok(c, "gfs"):
            return c
    return cands[-1]


def archive_factor_fields(pairs: list[tuple[str, str]]) -> None:
    """方案 B（2026-10-19 拍板）：把本轮读到的三源全量格点场原样归档。

    为什么存全量
    ------------
    `data/grid_index` 的因子层只存引擎**当前**读取的 10 个变量。剩下 8 个
    （icmr700/850、rh300/400/700、rh2m、pwat、tcwv）现在没用，但下次想试
    新公式时——grib 只留 7 天、NOMADS 约 10 天滚动、ERA5 是再分析（含事后
    同化信息，回测会虚高）——那时就永远拿不到了。所以这是给未来买的保险。

    为什么是复制而不是硬链接
    ------------------------
    `extract_grid` 里的 npz 会被同一 cycle 的重解码**原地覆盖**（open(wb)
    不改 inode），硬链接会把归档一起改坏——10-19 当天就手动重解码过两个
    cycle。25 MB/日、同卷复制 <1 秒，不值得为省这一步引入静默损坏。

    去重
    ----
    同名已存在且大小一致就跳过。主轮是 T00Z，而次日的前轮正是 T00Z，
    所以「前轮 GFS/ECMWF」第二天基本都命中已归档 → 净增约 gfs 19 + ecmwf 2.7
    + cams 3.5 = 25 MB/日 ≈ 9 GB/年，落在方案 B 的 10 GB 预算内。

    只复制、不解码、不转精度：归档的意义就是「原样保真」，任何转换都是风险。
    """
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    new = skip = miss = 0
    bytes_new = 0
    for src, cyc in pairs:
        f = GRID / f"{src}_{cyc}.npz"
        if not f.exists():
            miss += 1
            continue
        dst = ARCHIVE / f.name
        try:
            if dst.exists() and dst.stat().st_size == f.stat().st_size:
                skip += 1
                continue
            dst.write_bytes(f.read_bytes())
            sz = dst.stat().st_size
            if sz != f.stat().st_size:
                log(f"  ! 归档大小不符 {dst.name} {sz} != {f.stat().st_size}")
                continue
            new += 1
            bytes_new += sz
            log(f"  归档 {dst.name} {sz / 1e6:.1f} MB")
        except OSError as e:                                      # noqa: BLE001
            log(f"  ! 归档失败 {f.name} {type(e).__name__}")
    log(f"  因子归档：新增 {new} 个 ({bytes_new / 1e6:.0f} MB)、"
        f"已存在 {skip} 个、缺源 {miss} 个 → {ARCHIVE}")


# 同一天的日出 + 日落 → 竖向拼成一张（2026-10-29 要求：推送别刷屏）
# 为什么竖拼不用横拼：横拼后每张只剩半宽，手机上字号直接减半、看不清。
COMBO_PAIRS = [("t", "t_dawn", "t_dusk", "今天"),
               ("m", "m_dawn", "m_dusk", "明天"),
               ("d2", "d2_dawn", "d2_dusk", "后天"),
               ("d3", "d3_dawn", "d3_dusk", "第3天"),
               ("d4", "d4_dawn", "d4_dusk", "第4天")]


def make_combos(maps: Path) -> int:
    """把同一天的日出/日落拼成一张 `{src}_{tag}_combo_1080.png`。返回拼了几张。"""
    from PIL import Image
    n = 0
    for tag, dawn, dusk, _lab in COMBO_PAIRS:
        for src in ("gfs", "ecmwf"):
            p1 = maps / f"{src}_{dawn}_1080.png"
            p2 = maps / f"{src}_{dusk}_1080.png"
            if not (p1.exists() and p2.exists()):
                continue
            a, b = Image.open(p1), Image.open(p2)
            gap = 10
            out = Image.new("RGB", (a.width, a.height + b.height + gap), (255, 255, 255))
            out.paste(a, (0, 0))
            out.paste(b, (0, a.height + gap))
            out.save(maps / f"{src}_{tag}_combo_1080.png", "PNG", optimize=True)
            n += 1
    return n


def prune_web_dirs(keep_days: int = 45) -> int:
    """网页版大图按保留期回收（只删 `web/` 子目录，1080 归档图一律不动）。

    为什么需要：4000 宽 8 帧约 6.6 MB/轮、一天两轮 ≈ 13 MB/天 ≈ 4.8 GB/年，
    而 1080 主图才是"成品归档"。网页图是可再生的展示副本（有 grid_index 就能重出），
    留 45 天足够网页回溯，也把磁盘压在 ~600 MB。
    """
    base = ROOT / "data" / "maps"
    if not base.exists():
        return 0
    cutoff = datetime.now(BJT) - timedelta(days=keep_days)
    n = 0
    for d in base.iterdir():
        w = d / "web"
        if not w.is_dir():
            continue
        try:
            dd = datetime.strptime(d.name, "%Y-%m-%d").replace(tzinfo=BJT)
        except ValueError:
            continue
        if dd < cutoff:
            for f in w.glob("*"):
                f.unlink()
            w.rmdir()
            n += 1
    if n:
        log(f"  网页大图回收：{n} 个超过 {keep_days} 天的日期目录（只删 web/）")
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None, help="归属日（北京时间），默认今天")
    ap.add_argument("--archive-factors", action="store_true",
                    help="方案 B：把本轮三源全量格点场归档到 data/factor_archive"
                         "（只在下午轮开启，见 run_pipeline.sh）")
    ap.add_argument("--push", action="store_true", help="出图后推企微")
    ap.add_argument("--no-verify", action="store_true",
                    help="不附带昨日回验表（默认当天首轮会自动带上，见下）")
    ap.add_argument("--verify-date", default=None,
                    help="手动指定回验表日期（补发历史用）")
    # 2026-10-22 方案 B：陪跑批改为**下午轮默认执行**，不再依赖 run_pipeline.sh 传参。
    # 因此 run_pipeline.sh 保持原样不动（少改一处 shell = 少一处踩坑）。
    ap.add_argument("--no-skyglow", action="store_true",
                    help="不跑 Skyglow 陪跑批（默认下午轮自动跑；上午轮自动跳过）")
    ap.add_argument("--skyglow-batch", action="store_true",
                    help="（兼容旧参数，已默认开启，传了也不会重复跑）")
    ap.add_argument("--skyglow-limit", type=int, default=0,
                    help="陪跑批最多采多少城次（调试用，0=全量）")
    ap.add_argument("--skip-grid", action="store_true", help="跳过网格抽取，直接渲染")
    ap.add_argument("--skip-if-done", type=float, default=0.0,
                    help="若已有 N 小时内的完整产出则直接退出（PC 兜底任务用，避免与 NAS 重复推图）")
    args = ap.parse_args()

    day = (datetime.strptime(args.date, "%Y-%m-%d") if args.date
           else datetime.now(BJT)).replace(tzinfo=BJT)
    ymd = day.strftime("%Y-%m-%d")
    main_cyc = pick_cycle(day)
    prev_cyc = pick_cycle(day - timedelta(days=1))
    cams_cyc = pick_cams(day)
    log(f"round date={ymd} main={main_cyc} prev={prev_cyc} cams={cams_cyc}"
        "（今晨固定用前轮 12Z）")

    if args.skip_if_done:
        # NAS 与 PC 都会写 data/maps/<date>，两处任一已出齐就跳过
        for base in _data_dirs("maps"):
            d = base / ymd
            pngs = list(d.glob("*_1080.png")) if d.exists() else []
            if len(pngs) >= 8:
                age_h = (time.time() - max(p.stat().st_mtime for p in pngs)) / 3600
                if age_h < args.skip_if_done:
                    log(f"{d} 已有 {len(pngs)} 张图（{age_h:.1f}h 前），跳过")
                    return 0

    if not args.skip_grid:
        GRID.mkdir(parents=True, exist_ok=True)
        jobs = [("gfs", main_cyc), ("ecmwf", main_cyc), ("cams", cams_cyc),
                ("gfs", prev_cyc), ("ecmwf", prev_cyc)]
        for src, cyc in jobs:
            ok = run(["pipeline/extract_grid.py", "--cycle", cyc, "--source", src,
                      "--out", "data/extract_grid"], f"grid {src}/{cyc}")
            if not ok:
                log(f"  ! {src}/{cyc} 抽取失败（继续，覆盖率会体现）")

    ok = run(["pipeline/render_map.py", "--today", ymd,
              "--main-cycle", main_cyc, "--prev-cycle", prev_cyc,
              "--cams-cycle", cams_cyc], f"render {ymd}")
    maps = ROOT / "data" / "maps" / ymd
    # 排除按天拼接图，否则日志里「N 张 1080」会把 combo 也算进去
    n = (len([p for p in maps.glob("*.png") if "_combo_" not in p.name])
         if maps.exists() else 0)
    nweb = len(list((maps / "web").glob("*.png"))) if (maps / "web").exists() else 0
    ncombo = make_combos(maps) if maps.exists() else 0
    log(f"产出 {n} 张 1080 + {nweb} 张 4000（网页）+ {ncombo} 张按天拼接 → {maps}")

    # 方案 B：只在下午轮（15/16 点）归档全量，由 run_pipeline.sh 决定是否传参。
    # 放在渲染之后：图出不来时不该占磁盘；归档失败也不影响出图与推送。
    if args.archive_factors:
        archive_factor_fields([("gfs", main_cyc), ("ecmwf", main_cyc),
                               ("cams", cams_cyc),
                               ("gfs", prev_cyc), ("ecmwf", prev_cyc)])

    if args.push and n:
        bad = pre_push_check(ymd, main_cyc, cams_cyc, maps)
        if bad:
            log(f"  ! 推送前校验未通过：{'；'.join(bad)} → 今天不推图")
            alert_stop(ymd, bad)
        else:
            run(["tools/wecom_push_map.py", "--date", ymd], "wecom push map")
            push_verify(day, args)

    prune_web_dirs()

    if not args.no_skyglow:
        skyglow_batch(day, args)

    return 0 if ok else 1


def pre_push_check(ymd: str, main_cyc: str, cams_cyc: str, maps: Path) -> list[str]:
    """推送前的硬校验：任何一项不过就不推图。

    2026-11-13 加。此前抽取超时只标一个 `stale` 就带病跑完：图照出、库照写、
    消息照推，只在日志里留一行，没有任何拦截。11-12/11-13 连续两天 gfs 抽取
    超时都走了这条路，等于把「用了旧格点的图」当成正常产出发出去。
    宁可今天不发图，也不要发一张数据不新鲜的图。
    """
    bad: list[str] = []
    n = len([p for p in maps.glob("*_1080.png")]) if maps.exists() else 0
    if n < 18:                                    # 正常 20 帧（10 帧 × 2 轨）
        bad.append(f"帧数不足 {n}/20")
    for src in ("gfs", "ecmwf"):
        if not (GRID / f"{src}_{main_cyc}.npz").exists():
            bad.append(f"{src} 缺 {main_cyc} 格点")
    if not (GRID / f"cams_{cams_cyc}.npz").exists():
        bad.append(f"cams 缺 {cams_cyc} 格点")
    return bad


def alert_stop(ymd: str, problems: list[str]) -> None:
    """停推告警：用企微 webhook 发纯文字，不依赖图片链路。"""
    try:
        import requests
        hook = None
        for p in [d / "wecom_webhook" for d in _secrets_dirs()]:
            if p.exists():
                hook = p.read_text(encoding="utf-8").strip()
                break
        if not hook:
            log("  ! 无 webhook，停推告警未发出")
            return
        msg = (f"【SUNGLOWS 停推】{ymd} 推送前校验未通过，今天不推图\n"
               + "\n".join(f"· {x}" for x in problems)
               + "\n宁可缺一天，也不发用了旧数据的图。")
        requests.post(hook, json={"msgtype": "text", "text": {"content": msg}}, timeout=15)
        log("  ! 已发停推告警")
    except Exception as e:  # noqa: BLE001
        log(f"  ! 停推告警发送失败 {type(e).__name__}: {e}")


def skyglow_batch(day, args) -> None:
    """昨日 Skyglow 陪跑批：采 40 城概率 → 与我们同口径对齐 → 写 skyglow_peer.csv。

    默认执行（2026-10-22 方案 B），`--no-skyglow` 可关。
    为什么放在**推图之后**：一轮要 12–20 分钟，放前面会把 15:30 的推送拖到 15:50。
    为什么只跑下午轮：上午轮要出图+推图，且昨日数据在下午已完全落库。
    为什么外层要超时：40 城 × 最坏 70s ≈ 47 分钟，卡死会占住容器；2400s 兜底。
    """
    if datetime.now(BJT).hour < 12 and not os.environ.get("SUNGLOWS_FORCE_SKYGLOW"):
        log("非下午轮，跳过陪跑批")
        return
    yday = (day - timedelta(days=1)).strftime("%Y-%m-%d")
    cmd = ["tools/skyglow_peer.py", "--dates", yday, "--cities", "all", "--resume"]
    if args.skyglow_limit:
        cmd += ["--limit", str(args.skyglow_limit)]
    if run(cmd, f"skyglow batch {yday}", timeout=2400):
        run(["tools/skyglow_compare.py", "--date", yday], "skyglow compare")


def push_verify(day, args) -> None:
    """推昨日回验表。**只在当天首轮**（BJT 12 点前）推一次，用状态文件去重。

    为什么限定首轮：图一天推两次，回验表一天只需要一张。09:00 那轮正好是
    "昨天的结果都出来了、今天的还没发生"的时间点。PC 兜底任务 17:30 跑，自动跳过。
    """
    if args.no_verify:
        return
    yday = args.verify_date or (day - timedelta(days=1)).strftime("%Y-%m-%d")
    state = ROOT / "data" / "verify" / ".pushed"
    key = f"{day.strftime('%Y-%m-%d')}:{yday}"
    done = state.read_text(encoding="utf-8") if state.exists() else ""
    if key in done:
        log(f"回验表 {yday} 今天已推过，跳过")
        return
    if not args.verify_date and datetime.now(BJT).hour >= 12:
        log("非首轮（BJT>=12），不推回验表")
        return
    # 先出「勾选表」xlsx（手机/电脑都能打开勾选），再推 PNG 概览
    run(["tools/verify_sheet.py", "--date", yday], f"verify sheet {yday}")
    cmd = ["tools/verify_table.py", "--date", yday, "--push"]
    if os.environ.get("SUNGLOWS_DRY"):
        cmd.append("--dry")
    if run(cmd, f"verify {yday}"):
        state.parent.mkdir(parents=True, exist_ok=True)
        with open(state, "a", encoding="utf-8") as fh:
            fh.write(key + "\n")


if __name__ == "__main__":
    sys.exit(main())
