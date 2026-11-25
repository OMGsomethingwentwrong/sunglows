"""save_grid.py — 格点鲜艳度快照落库（G5）

为什么单独成文件
----------------
`calc_grid.calc_grid()` 算出的场目前只喂给渲染，渲完就丢；要做后续分析
（格点时序、区域统计、H7 格点化标定）必须有可回溯的历史场。这里只做
「存」这一件事，不参与计算，避免把存档逻辑耦合进渲染链路。

设计取舍
--------
1. **按轮快照，不按日覆盖**：一天出 2 轮图（09/16），两轮用的 cycle 不同、
   值也不同。若按日存，16 点会静默覆盖 9 点，等于丢一半历史。故文件名带主轮次。
2. **结果层 + 输入因子层**（2026-10-19 起）：
   - 结果层（vivid / valid / grade）不可复算——引擎参数一变，历史就变了；
   - 因子层（11 个引擎输入场）用来**换公式重跑**。原始 grib 只留 7 天、
     解码缓存只留 3 天，而 GFS/CAMS 公开存档是滚动窗口、ERA5 又是再分析
     （事后同化，不是当时的预报）→ **不存因子就等于永远失去那次预报的可回测性**。
   - 只存**公式真正读到的 11 个**（calc_grid.FACTOR_KEYS），不是全部 21 个。
3. **npz 而非数据库**：4 帧 × 209 × 281 结果层 ≈ 200 KB，加因子层约 5 MB/轮。
   这个量级上 SQLite 反而是 10~30 倍体积，且写入慢。
4. **float32 不降到 float16**：icmr 量级 ~1e-5，float16 会下溢成 0，复算就废了。

格式
----
{out}/{归属日}_{主轮次}.npz
    vivid   (n, 209, 281) float32   NaN = 无数据
    valid   (n, 209, 281) bool      该格点该帧是否有效
    grade   (n, 209, 281) int8      -1=无数据 0=无烧 1=轻微 2=明显 3=大烧 4=世纪
    fac_*   (n, 209, 281) float32   输入因子（tcc/mcc/lcc/hcc/icmr300-500/rh500/rh850/tcwv/aod550）
    lat     (209,) float32
    lon     (281,) float32
    frames  (n,) <U8                t_dawn / t_dusk / m_dawn / m_dusk
    meta    标量 JSON 字符串         cycle、覆盖率、生成时间、引擎开关、含哪些因子
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

# 分档阈值与 calc_index.GRADES 对齐（0.2 / 0.4 / 1.0 / 2.0）
GRADE_EDGES = (0.2, 0.4, 1.0, 2.0)
# ★ 必须与 render_map.DAILY 同步。漏改不会报错，只会**静默丢弃**数组里的多帧
#   （第 82 行 `keys = [k for k in FRAME_ORDER if k in frames]`），
#   图上出了 10 帧、库只存 4 帧，partial 还是 False —— 2026-10-29 扩到 5 天时踩过。
FRAME_ORDER = ("t_dawn", "t_dusk", "m_dawn", "m_dusk",
               "d2_dawn", "d2_dusk", "d3_dawn", "d3_dusk", "d4_dawn", "d4_dusk")


def to_grade(vivid: np.ndarray) -> np.ndarray:
    """float 场 → int8 分档；NaN 记 -1。"""
    out = np.full(vivid.shape, -1, dtype=np.int8)
    ok = np.isfinite(vivid)
    if ok.any():
        g = np.digitize(vivid[ok], GRADE_EDGES).astype(np.int8)
        out[ok] = g
    return out


@dataclass
class Snapshot:
    """一帧的结果，字段与 calc_grid 的返回同名，便于直接塞进来。

    factors：该帧事件时刻的输入因子（calc_grid 返回的 factors）。
    缺省 None 时只存结果层，与旧版本兼容。
    """
    vivid: np.ndarray
    valid: np.ndarray | None = None
    factors: dict | None = None


def save_snapshot(out_dir: Path, belong_date: str, main_cycle: str,
                  frames: dict[str, Snapshot], lat: np.ndarray, lon: np.ndarray,
                  meta: dict | None = None) -> Path | None:
    """把 n 帧结果写成一个 npz。帧不全（<4）时只打警告仍写，但 meta 标 partial。

    返回落盘路径；写入失败返回 None（调用方不应因此中断渲染）。
    """
    if not frames:
        print("[grid] 无帧可存，跳过落库", flush=True)
        return None

    keys = [k for k in FRAME_ORDER if k in frames] or sorted(frames)
    v = np.stack([np.asarray(frames[k].vivid, dtype=np.float32) for k in keys])
    vd = frames[keys[0]].valid
    if vd is None:
        valid = np.isfinite(v)
    else:
        valid = np.stack([np.asarray(frames[k].valid if frames[k].valid is not None
                                     else np.isfinite(frames[k].vivid), dtype=bool)
                          for k in keys])
    shape_ok = all(frames[k].vivid.shape == (len(lat), len(lon)) for k in keys)
    if not shape_ok:
        print("[grid] 网格形状与 lat/lon 不一致，拒绝落库", flush=True)
        return None

    grade = np.stack([to_grade(x) for x in v])

    # ---- 因子层：只有当所有帧都带同一组因子时才存，避免半截数据 ----
    fac_arrays: dict[str, np.ndarray] = {}
    fac_keys: list[str] = []
    if all(frames[k].factors for k in keys):
        common = set(frames[keys[0]].factors or {})
        for k in keys[1:]:
            common &= set(frames[k].factors or {})
        for name in sorted(common):
            try:
                stack = np.stack([np.asarray(frames[k].factors[name], dtype=np.float32)
                                  for k in keys])
            except ValueError:
                continue
            if stack.shape != v.shape:
                continue
            fac_arrays[f"fac_{name}"] = stack
            fac_keys.append(name)

    m = dict(meta or {})
    m.setdefault("belong_date", belong_date)
    m.setdefault("main_cycle", main_cycle)
    m.setdefault("saved_at", datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"))
    m["frames"] = list(keys)
    m["partial"] = len(keys) < len(FRAME_ORDER)
    m["factor_keys"] = fac_keys
    m["n_lat"], m["n_lon"] = int(len(lat)), int(len(lon))
    # 关键统计量随档存一份，避免以后每次分析都要解压全量
    with np.errstate(invalid="ignore"):
        m["valid_ratio"] = float(np.isfinite(v).mean())
        m["p90"] = float(np.nanpercentile(v, 90)) if np.isfinite(v).any() else None
        m["max"] = float(np.nanmax(v)) if np.isfinite(v).any() else None

    out_dir = Path(out_dir)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        # 建不了目录（权限/只读挂载）也不能把渲染拖挂：图已经出完了，
        # 存档失败只损失一格历史，返回 None 让调用方继续。
        print(f"[grid] 目录创建失败 {type(e).__name__}: {e}", flush=True)
        return None
    p = out_dir / f"{belong_date}_{main_cycle}.npz"
    try:
        np.savez_compressed(
            p, vivid=v, valid=valid, grade=grade,
            lat=np.asarray(lat, dtype=np.float32),
            lon=np.asarray(lon, dtype=np.float32),
            frames=np.asarray(keys),
            meta=np.asarray(json.dumps(m, ensure_ascii=False)),
            **fac_arrays,
        )
    except Exception as e:                                        # noqa: BLE001
        print(f"[grid] 落库失败 {type(e).__name__}: {e}", flush=True)
        return None

    kb = p.stat().st_size / 1024
    print(f"[grid] 快照已存 {p.name}  {len(keys)} 帧  因子 {len(fac_keys)} 个  "
          f"{kb:.0f} KB  有效 {m['valid_ratio'] * 100:.0f}%  P90={m['p90']}", flush=True)
    return p


def load_snapshot(path: Path) -> tuple[np.ndarray, dict]:
    """读回一帧快照 → (vivid 数组, meta)。给分析脚本用。"""
    d = np.load(path, allow_pickle=False)
    return d["vivid"], json.loads(str(d["meta"]))
