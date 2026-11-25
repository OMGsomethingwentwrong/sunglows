# 凭据文件模板

本目录是**模板**，可以提交到 Git。
真实凭据请放在项目根目录的 `secrets/`（已被 `.gitignore` 排除，永不入库）。

## 使用方法

```bash
cp -r secrets.example secrets
# 然后逐个填入真实值
chmod 600 secrets/*
```

## 文件说明

| 文件 | 内容 | 从哪里获取 |
|---|---|---|
| `wx_appid` | 小程序 AppID（`wx` 开头 18 位） | 微信公众平台 → 开发 → 开发管理 → 开发设置 |
| `wx_appsecret` | 小程序 AppSecret（32 位） | 同上，点「重置」生成，只显示一次 |
| `wx_cloud_env` | 云开发环境 ID（如 `cloud1-xxxxxxxx`） | 微信开发者工具 → 云开发控制台 → 设置 |
| `wecom_webhook` | 企业微信群机器人 webhook 完整 URL | 企业微信群 → 群设置 → 群机器人 → 添加 |
| `cdsapirc` | CDS API 密钥（两行：url + key） | https://cds.climate.copernicus.eu → 用户页 |

## 注意

- 这些都是**写文件**形式而非环境变量，因为管线跑在容器里，挂载目录比注入环境变量更简单。
- `wx_appsecret` 一旦泄露，任何人都能以你的小程序身份调用微信接口。泄露后立刻去后台重置。
- 本项目的代码里**不包含任何真实凭据**，克隆下来直接跑不会用到别人的密钥。
