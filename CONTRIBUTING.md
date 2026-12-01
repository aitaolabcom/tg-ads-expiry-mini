# 贡献指南

感谢反馈。项目目标是**简洁的 Telegram 广告到期与续费提醒**，请不要加入频道自动发帖、置顶、营销群发或支付网关等与目标无关的功能。

本地开发：Python 3.12+、`pip install -r requirements-dev.txt`、`python -m pytest -q`。

提交 Issue/PR 前请确认：不包含 Token、真实数据库、个人信息；代码可由非 root Docker 用户执行；续费和提醒仍具幂等保护；时间为 `Asia/Shanghai`、币种仅 USDT。

本项目按 [MIT License](LICENSE) 授权。
## 贡献授权与来源

提交 Issue、Pull Request 或补丁前，请确认自己有权提交其中的代码、图片、文档等材料。任何引用或改编自第三方的受保护内容，应说明来源、适用许可证，并保留必要的版权与授权声明。

向本仓库提交代码贡献，即表示同意该贡献按本仓库现行的 MIT License 向其他用户提供许可；本规则不转让贡献者的版权，也不能替代第三方权利人的同意。
