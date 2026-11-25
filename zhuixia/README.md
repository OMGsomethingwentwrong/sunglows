# 追霞 GOGLOW — 小程序工程

## 怎么打开

1. 打开**微信开发者工具**（未安装的话官网下载稳定版）
2. 选「导入项目」→ 目录选仓库里的 `zhuixia/`
3. AppID 会自动读 `project.config.json` 里的值；若提示无权限，选「测试号」也能跑界面
4. 点确定，编译

**现在就能看到效果** —— 4 张演示图已放在 `miniprogram/assets/demo/`，不需要云环境。

## 当前状态（2026-11-13）

| 项 | 状态 |
|---|---|
| 首页（时间轴 + 大图 + 打卡 UI + banner 占位） | ✅ 可跑 |
| 我的页（品牌 + 免责说明 + 清除数据入口） | ✅ 可跑 |
| 数据源 | **本地 demo**（`utils/constants.js` 里 `CLOUD_ENV` 为空） |
| 云函数 | ⬜ 待建（`cloudfunctions/` 为空） |
| 手动选城市（定位降级第 2 级） | ⬜ 待建 |
| 扫码/反馈页 | ⬜ 待建 |

## 数据怎么切换

`miniprogram/utils/constants.js` 顶部：

```js
const CLOUD_ENV = '';   // 填云开发环境 ID（形如 zhuixia-3gxxxxxx）
```

- **留空** → 走 `MOCK_MANIFEST` + 本地图，用于调界面
- **填了** → `utils/cloud.js` 自动改从云数据库 `meta` 集合的 `latest` 文档读清单

清单结构与 mock 完全一致，切过去不用改页面代码：

```json
{
  "date": "2026-11-13",
  "cycle": "06Z",
  "updated": "2026-11-13 15:52",
  "next": "21:00",
  "frames": [
    { "key": "t_dusk", "label": "今晚", "eventTime": "17:01", "url": "https://.../t_dusk.webp" }
  ]
}
```

## 设计约定（改样式前先看）

| 约定 | 原因 |
|---|---|
| 四个帧的 `key` 顺序固定：`t_dawn → t_dusk → m_dawn → m_dusk` | 默认帧选择依赖这个顺序 |
| 默认帧 = 「下一个还没发生的事件」（6/12/18 点分界） | 用户关心能不能去拍，不是刚发生了什么 |
| 打卡四档 `0/1/2/3` 对应 `没烧/一般/很好/大烧` | 与预报阈值 0 / 0.2~0.4 / 0.4~1.0 / ≥1.0 对位，方便日后校准 |
| 文案禁词：预报、预警、气象、天气、降雨 | 类目是「工具 > 信息查询」，越界会被驳回 |
| 广告位 `AD_UNIT_ID` 留空时不渲染 `<ad>` | 流量主没开通前避免报错 |

## 目录结构

```
zhuixia/
├── project.config.json          项目配置（AppID 在此）
├── miniprogram/
│   ├── app.js / app.json / app.wxss
│   ├── sitemap.json
│   ├── utils/
│   │   ├── constants.js         帧定义、档位、mock 清单、CLOUD_ENV
│   │   └── cloud.js             清单读取、openid、打卡/反馈提交
│   ├── pages/
│   │   ├── index/               首页
│   │   └── mine/                我的
│   └── assets/
│       ├── brand/avatar_144.png
│       └── demo/*.webp          演示图（上线前删）
└── cloudfunctions/              云函数（待建）
```

## 已知待办

- [ ] 云开发开通后填 `CLOUD_ENV`，建 `meta` 集合 + `latest` 文档
- [ ] 写 `login` / `submitReport` / `submitFeedback` 三个云函数
- [ ] 加 `pages/city`（定位被拒时手动选城市）
- [ ] 加 `pages/feedback`
- [ ] tabBar 图标（现在是纯文字 tab，能跑但不好看）
- [ ] 上线前删掉 `assets/demo/`（356 KB）
