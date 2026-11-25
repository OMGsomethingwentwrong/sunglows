"""C1 标定层 —— 借鉴 Skyglow 的「物理量 → logit → 岭回归 + logistic」出口。

★ 当前结论：**不可用，默认关闭**（`W["c1_enable"] = False`）。保留代码备查。

为什么保留而不是删掉：
  1. 我们所有因子都是手调乘子，没有从因子到分数的正规统计出口——这个缺口是真的；
  2. 样本量一到位（正样本 ≥50）它就该重跑一次；
  3. 现在重跑只需要 `python tools/calib_fit.py`（会打印交叉验证表），不需要重新设计。

为什么现在判死（生产口径 n=874，5 折按日期分组，正样本 16）：
  · 岭回归 log1p(y)：MAE 0.061→0.040，**召回@0.4 = 0%**（16 个正例一个都报不出）
  · 加权岭回归 α=3/8/20/50：召回 0% / 0% / 19% / 44%，精确率 ≤12%，MAE 0.142
  · 两段式（岭回归 + logistic + 保序回归）：MAE 0.039~0.043，召回仍是 0%
根因有三条，缺一不可：
  1. 838 个样本里 16 个正例（1.9%），回归的最优解是把一切拉向 0 —— MAE 好看、事件全丢；
  2. 基线自身的**排序**已经不错（AUC 0.815），重标定不改变排序，只能在同一条 ROC 上
     挪操作点；
  3. 而那条 ROC 是平的：阈值 0.4→0.15，报出数 46→92（翻倍），只多捞回 1 个正例。
     → 说明 9 个漏报**根本不在阈值边缘**（值都在 0.005~0.04），缩放救不了。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
COEF = ROOT / "pipeline" / "calib_coef.json"

FEATS = ("log1p_v", "mh", "lcc", "aod", "log_ice", "rh_grad")


def design(vivid, feats: dict) -> np.ndarray:
    """按 FEATS 顺序拼设计矩阵（不含截距）。"""
    import numpy as _np
    mcc = feats.get("mcc", _np.nan)
    hcc = feats.get("hcc", _np.nan)
    mh = (0.6 * _np.nan_to_num(mcc) + 0.9 * _np.nan_to_num(hcc)) / 100.0
    ice = _np.nan_to_num(feats.get("icmr300", _np.nan)) + \
        _np.nan_to_num(feats.get("icmr400", _np.nan)) + \
        _np.nan_to_num(feats.get("icmr500", _np.nan))
    cols = {
        "log1p_v": _np.log1p(_np.maximum(vivid, 0.0)),
        "mh": mh,
        "lcc": _np.nan_to_num(feats.get("lcc", _np.nan)) / 100.0,
        "aod": _np.nan_to_num(feats.get("aod550", _np.nan), nan=0.3),
        "log_ice": _np.log1p(ice * 1e5),
        "rh_grad": _np.nan_to_num(feats.get("rh500", _np.nan)
                                  - feats.get("rh850", _np.nan)) / 30.0,
    }
    return _np.column_stack([cols[k] for k in FEATS])


def load() -> dict | None:
    if not COEF.exists():
        return None
    try:
        return json.loads(COEF.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def apply(vivid: float, feats: dict, coef: dict | None = None) -> float:
    """把引擎分数映射到标定后的分数。系数缺失时原样返回（安全兜底）。

    映射形式：score = expm1(β·z)，再按 `prob` 段的阈值整体缩放（可选）。
    """
    coef = coef or load()
    if not coef:
        return vivid
    x = design(np.asarray([vivid], dtype=float), feats)[0]
    z = (x - np.asarray(coef["mu"])) / (np.asarray(coef["sd"]) + 1e-9)
    beta = np.asarray(coef["beta"])
    pred = float(beta[0] + z @ beta[1:])
    out = float(np.expm1(max(pred, 0.0)))
    return round(out, 3)


def save(coef: dict) -> None:
    COEF.write_text(json.dumps(coef, ensure_ascii=False, indent=1), encoding="utf-8")
