# 配置说明

本项目区分两类配置，混在一起是开源项目最常见的泄密原因。

| 类型 | 放哪 | 是否入库 | 内容 |
|---|---|---|---|
| **凭据** | `secrets/` | ❌ 永不 | AppSecret、webhook、API key、账号密码 |
| **参数** | `config/config.json` | ❌ 不入库 | 网格范围、色阶、路径、开关 |
| 参数模板 | `config/config.example.json` | ✅ 入库 | 上面那份的示例，带注释 |

## 快速上手

```bash
cp -r secrets.example secrets           # 凭据
cp config/config.example.json config/config.json   # 参数（可选，不建就用代码默认值）
```

## 为什么参数也要单独放

现有代码里这些值以常量形式写在 `pipeline/render_map.py` 与
`pipeline/calc_index.py` 顶部——开箱即可运行，不强制生成 `config.json`。
`config.example.json` 的价值是**告诉你哪些值可以改、改了会影响什么**，
避免去翻几十个源文件找常量。

需要把参数外置时，在代码里读 `config/config.json` 覆盖对应常量即可；
本项目自身的生产流程仍使用代码内常量，以保证渲染结果可复现。

## 改色阶的两个前提

1. `config.example.json` 的 `grades` 与 `pipeline/calc_index.py` 的 `GRADES`
   **必须一致**——图上的颜色按渲染色阶上色，文字标注按 GRADES 判定，
   两边不一致就会出现「图上橙红、文字写中等」的错位。
2. 色阶改动后**历史图不可直接比较**，需要整批重出。

## 路径与 SUNGLOWS_ROOT

`scripts/*.sh` 用环境变量定位项目根目录，默认 `/volume1/sunglows`（群晖 NAS 挂载点）：

```bash
SUNGLOWS_ROOT=/path/to/sunglows sh scripts/run_pipeline.sh
```

在普通 Linux 或 macOS 上跑，务必显式传这个变量，否则脚本会去找一个不存在的目录。
