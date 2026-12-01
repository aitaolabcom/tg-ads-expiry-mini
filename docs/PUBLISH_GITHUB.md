# 发布到个人的另一个 GitHub 账号（v1.0.8）

**只在自己的 Windows 电脑上执行，勿在正在运行 Bot 的服务器目录操作。** 公开的是源码 ZIP，禁止将 `.env`、Token、SQLite 客户库、绑定链接、客户消息和备份带入仓库。

## Windows / PowerShell（推荐）

1. 下载 `TG-Ads-Expiry-Mini-v1.0.8-Other-GitHub-Public.zip` 并解压；进入其中的 `tg-ads-expiry-mini-v1.0.8` 文件夹。
2. 安装 Git for Windows 和 GitHub CLI，重新打开 PowerShell。
3. 登录**准备开源的另一个 GitHub 账号**：`gh auth login --web`，在浏览器内确认登录的用户身份。如果多个账号已登录，执行 `gh auth switch --user 另一个账号用户名`。
4. 执行 `gh api user --jq .login`，应输出目标 GitHub 用户名，**不能是 Byusdt**。
5. 在解压目录的 PowerShell 中执行：

```powershell
.\scripts\publish-github.ps1 -Owner "另一个账号用户名"
```

脚本会验证活跃账号身份，再初始化本地 Git、提交代码、在该账号下创建公开仓库 `tg-ads-expiry-mini`、推送 `main`、推送 `v1.0.8` 标签，并创建公开 GitHub Release。**如果身份不匹配，直接停止，不会推到 Byusdt。**

## macOS / Linux

在干净的解压目录中执行：

```bash
gh auth login --web
gh auth switch --user YOUR_OTHER_ACCOUNT
gh api user --jq .login
bash scripts/publish-github.sh YOUR_OTHER_ACCOUNT
```

## 发布后检查

- 打开 `https://github.com/YOUR_OTHER_ACCOUNT/tg-ads-expiry-mini`，显示 **Public**。
- 存在 `README.md`、`LICENSE`、`.env.example`、`compose.yaml`、`botapp/` 和 `docs/DEPLOYMENT.md`。
- Releases 页面存在 `v1.0.8`；GitHub Actions 工作流可正常运行（未在生产环境测试长时间自动提醒）。
- 仓库绝不能包含 `.env`、Bot Token、数据库、广告客户资料、备份、私密绑定链接。
- 更新仓库地址：首次发布后，将 README 与部署文档中 `YOUR_GITHUB_USERNAME` 替换为实际用户名。

## 部署与上线无关

发布 GitHub **不需要**停止或修改当前 Ubuntu 服务器上的任何服务、Token 或客户数据库。此项目不提供频道自动发布/编辑/置顶功能。
