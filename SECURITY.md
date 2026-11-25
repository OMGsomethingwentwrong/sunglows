# 安全策略

## 报告安全问题

如果你发现安全相关的问题（凭据泄露、越权访问、注入等），**请不要开公开 issue**。
通过仓库主页的 Security 标签页 → Report a vulnerability 私下提交，或联系维护者。

我们会在确认后尽快修复，并在修复完成后公开说明。

## 本仓库不含凭据

设计原则：**代码与凭据物理分离**。

- 所有真实凭据放在 `secrets/`，该目录已被 `.gitignore` 排除
- 仓库内只有 `secrets.example/` 模板，内容全是占位符
- 唯一例外的公开标识：小程序 AppID 与云开发环境 ID 写在
  `zhuixia/project.config.json` 与 `zhuixia/miniprogram/utils/constants.js`。
  这两个值在运行时会随前端包下发，任何用户抓包都能看到，不构成机密；
  **AppSecret 绝不在代码中出现**。

## 如果你 fork 了本项目

1. 用 `cp -r secrets.example secrets` 建立自己的凭据目录
2. 不要把 `secrets/`、`config/config.json`、`.env` 提交上去
3. 提交前跑一遍自检：

```bash
git status --short          # 看有没有意外新增的敏感文件
git grep -n "appsecret\|password\|webhook" -- . ':!secrets.example' | head
```

4. 万一已经推上去了：立刻到对应平台**重置密钥**（改密码不够，密钥已进入历史），
   再清理历史。重置永远优先于清理——历史可以被人克隆过。
