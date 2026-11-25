# 贡献指南

## 开发环境

```bash
git clone <repo>
cd sunglows
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

`cfgrib` / `eccodes` 需要系统级的 eccodes 库，pip 装不上时改用 conda：

```bash
conda install -c conda-forge cfgrib eccodes
```

## 目录职责

| 目录 | 职责 | 改动注意 |
|---|---|---|
| `pipeline/` | 数据下载 → 格点提取 → 指数计算 → 出图 | 算法改动请附前后对比数据 |
| `zhuixia/` | 微信小程序 + 云函数 | 云函数改动需要在开发者工具里重新部署 |
| `scripts/` | 服务器上的轮次调度脚本 | 只放可参数化的通用脚本，一次性脚本不要提交 |
| `assets/` | 字体与品牌图 | 新增字体请确认许可证并在 NOTICE 登记 |

## 改动原则

1. **算法改动必须给数据**。这类项目最容易出现「我觉得更准了」的改动。
   提交说明里请写清：样本量、指标（MAE / 分级一致率 / 召回）、对比基线。
   没有数据支撑的调参不接受。
2. **不要提交数据**。`data/` 下的气象原始数据、格点快照、生成图都很大，
   已在 `.gitignore` 排除，请勿用 `-f` 强推。
3. **不要提交凭据**。见 SECURITY.md。
4. **文案改动的合规红线**：「气象」「预报」「预警」等词属于专项资质范围，
   面向用户的文案请避免使用，改用「参考值」「判断」等表述。

## 提交信息

```
<模块>: <一句话说明>

<为什么这么改，附数据或截图>
```

模块用 `pipeline` / `miniprogram` / `scripts` / `docs`。

## 提 PR 前自检

```bash
python -m compileall pipeline            # 语法
node --check zhuixia/miniprogram/pages/index/index.js
git status --short                        # 确认没混入数据或凭据
```
