# SUNGLOWS · 火烧云观赏指数

把公开气象数据算成一张「哪里、什么时候可能出现好看的朝霞/晚霞」的参考图。

不是气象预报。是一套**可复现的数值推算管线 + 一个微信小程序端**：
从 NOAA / ECMWF / CAMS 拉数据，提取格点因子，计算鲜艳度指数，渲染成全国图，
再由小程序展示、收集实况反馈。

> 输出的数值与颜色只表示「条件是否有利」，实际天空受地形与局地天气影响。
> 请结合现场判断，别把它当成出行决策的唯一依据。

---

## 产出长什么样

- **全国 0.25° 格点图**，覆盖 70–140°E / 3–56°N
- **6 个时次**：今天 / 明天 / 后天 × 日出 / 日落
- **两套数据轨**：GFS 与 ECMWF 各出一版，便于对照
- **9 档色阶**：`<0.2` 不上色 → 淡黄 → 橙 → 朱红 → 紫红
- 输出尺寸 1080px（移动端）与 4000px（存档）

## 项目结构

```
pipeline/            核心管线（下载 → 提取 → 计算 → 渲染）
  download_gfs.py      NOAA GFS 场数据
  download_ec.py       ECMWF Open Data
  download_cams.py     CAMS 气溶胶光学厚度
  extract_grid.py      原始场 → 格点因子快照（npz）
  calc_index.py        格点/城市 → 鲜艳度指数（含分级）
  render_map.py        指数网格 → 全国图（纯 PIL，无 matplotlib）
  render_round.py      一轮完整流程的编排
  solar.py / solar_vec.py   太阳几何
  export_city_values.py     导出 370 城数值，供小程序城市查询

zhuixia/             微信小程序 + 云函数
  miniprogram/         前端（原生小程序，无框架）
  cloudfunctions/      云函数（登录、打卡、反馈、资料）

scripts/             服务器上的轮次调度
  run_pipeline.sh      一次完整轮次（下载 → 渲染 → 同步）
  run_render.sh        仅重跑渲染
  run_maps.sh          第三方地图抓取（上游已停止更新，脚本保留）
  perf_sample.sh       轮次内的资源采样

assets/              字体与品牌图
data/                地理底图与城市表（大数据不入库，见 .gitignore）
config/              参数说明与模板
secrets.example/     凭据模板（真实凭据放 secrets/，永不入库）
```

## 数据流

```
NOAA GFS ─┐
ECMWF ────┼─→ 原始场(grib2) ─→ extract_grid.py ─→ 格点因子快照(.npz)
CAMS ─────┘                                            │
                                                       ↓
                                              calc_index.py（指数 + 分级）
                                                       │
                                        ┌──────────────┴──────────────┐
                                        ↓                             ↓
                                 render_map.py                 export_city_values.py
                              （全国图 × 6 帧 × 2 轨）          （370 城数值 JSON）
                                        ↓                             ↓
                                   小程序展示 ←──────────── 云开发存储
                                        ↓
                                   用户打卡（实况反馈）
```

## 快速开始

### 1. 依赖

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv/Scripts/activate
pip install -r requirements.txt
```

`cfgrib` 与 `eccodes` 依赖系统库，pip 装失败时改用 conda 最省事：

```bash
conda install -c conda-forge cfgrib eccodes
```

### 2. 凭据

```bash
cp -r secrets.example secrets
```

按 `secrets.example/README.md` 逐个填。只跑渲染的话，只需要
`cdsapirc`（下载 CAMS 用）；微信相关凭据只有跑小程序同步时才需要。

### 3. 跑一轮

```bash
# 拉数据
python pipeline/download_gfs.py --cycle 2026112500
python pipeline/download_cams.py

# 原始场 → 格点快照
python pipeline/extract_grid.py --cycle 2026112500 --source gfs \
    --out data/extract_grid

# 渲染（单帧，便于调试）
python pipeline/render_map.py --today 2026-11-25 --main-cycle 2026112500 \
    --only t_dusk --widths 1080 --out data/maps/2026-11-25

# 完整一轮（含 6 帧 × 2 轨）
sh scripts/run_pipeline.sh
```

`run_pipeline.sh` 用 `SUNGLOWS_ROOT` 定位项目根目录，默认 `/volume1/sunglows`
（群晖 NAS 挂载点）。在其他环境跑必须显式指定：

```bash
SUNGLOWS_ROOT="$PWD" sh scripts/run_pipeline.sh
```

## 小程序端

用微信开发者工具直接导入 `zhuixia/` 目录。

两处需要改成你自己的：

| 位置 | 改什么 |
|---|---|
| `zhuixia/project.config.json` | `appid` — 你的小程序 AppID |
| `zhuixia/miniprogram/utils/constants.js` | `CLOUD_ENV` — 你的云开发环境 ID |

`CLOUD_ENV` 留空时，小程序会走 `assets/demo` 下的本地演示图，
**没有云环境也能先把交互跑通**，这点对 fork 后快速验证很有用。

云函数（`zhuixia/cloudfunctions/`）需要在开发者工具里右键
「创建并部署：云端安装依赖」逐个部署。前端上传和云函数部署是两件独立的事，
漏了后者会在调用时报「云函数不存在」。

## 数据来源与合规

| 来源 | 内容 | 条款 |
|---|---|---|
| NOAA GFS | 云量、湿度、风场 | 美国政府作品，公有领域 |
| ECMWF Open Data | 同上，另一套模式 | 需遵守 ECMWF 开放数据许可 |
| CAMS (Copernicus) | 气溶胶光学厚度 | 需注册 CDS API，遵守 Copernicus 条款 |
| 行政边界底图 | 国界、九段线、城市中心点 | DataV GeoAtlas 等公开数据，见下 |
| 省级边界 | `data/import/tianmap_prov.geojson` | **不随仓库分发**，需自行从天地图获取（见下） |

三个要点：

- **代码开源不等于数据可分发。** `data/` 下的原始气象场（grib2）、格点快照（npz）、
  渲染结果都在 `.gitignore` 里，本仓库不包含它们。

- **省级边界需自行补齐。** 渲染要读 `data/import/tianmap_prov.geojson`，
  该文件来自天地图（有独立使用条款，不宜由本仓库再分发），因此未纳入版本库。
  自行获取后按原路径放入即可跑通渲染：

  ```
  天地图 → 开发资源 → 行政区划服务/数据下载 → 省级面数据（GeoJSON）
  → 保存为 data/import/tianmap_prov.geojson（需含 properties.name 字段）
  ```

  缺这个文件时渲染会跳过省界与九段线图层，仍能出图，但对外发布不合规。
- 项目输出的是**参考值**，文案上刻意避免「气象」「预报」「预警」等表述——
  这些词在国内属专项资质范围。
- 中国境内地图对外发布需使用经审核的底图并标注审图号，这是硬性要求。
  fork 后若面向公众发布，请自行处理。

## 算法概要

计算思路（具体权重见 `pipeline/calc_index.py`）：

1. **几何**：算目标时刻的太阳高度角与方位角，判断「这个时刻有没有可能形成霞光」
2. **云的分层结构**：高云作幕布、中云定质感、低云遮挡视线——三者对结果的作用方向不同，
   所以要分层取值，而不是用总云量
3. **气溶胶**：AOD 高会让低角度阳光衰减，但过高又会灰化色彩，是单向衰减关系
4. **湿度与温度露点差**：判断空气是否干净、有没有雾霾
5. **一致性修正**：同一事件、邻近城市的结果做一致性检验，明显偏离的做折扣——
   相邻城市对同一片天空的判断不该差出三个档

输出是从 0 起的连续值，分级阈值为
`0.05 / 0.2 / 0.4 / 0.6 / 1.0 / 1.5 / 2.0`，对应「小烧 → 世纪大烧」。

与第三方代理数据比对，MAE 约 **0.06**——平均偏差不到一个分级的宽度。
这个数字的含义是「与代理真值的一致度」，不是观测意义上的准确率。

## 已知限制

- **召回偏低**：宁可漏报也不滥报是刻意取舍，所以「没标红但实际烧了」
  比「标红了但没烧」更常见
- **格点不是样本**：0.25° 网格值不能当城市级精度用，城市值取的是邻域有效均值
- **GFS 与 ECMWF 会分歧**：两轨结果不一致时以哪套为准，取决于你的经验判断
- 渲染用纯 PIL 手绘，不支持投影变换之外的复杂图层

## 贡献

见 [CONTRIBUTING.md](CONTRIBUTING.md)。算法类改动请附样本量、指标和对比基线。

## 许可

代码采用 [MIT License](LICENSE)。

第三方资产与数据来源见 [NOTICE](NOTICE)。
「追霞 GOGLOW」名称与 `assets/brand/` 下的标识不在 MIT 许可范围内。
