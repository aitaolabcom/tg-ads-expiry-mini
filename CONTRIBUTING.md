# 贡献指南

感谢反馈。项目目标是**简洁的 Telegram 广告到期与续费提醒**，请不要加入频道自动发帖、置顶、营销群发或支付网关等与目标无关的功能。

本地开发：Python 3.12+、`pip install -r requirements-dev.txt`、`python -m pytest -q`。

提交 Issue/PR 前请确认：不包含 Token、真实数据库、个人信息；代码可由非 root Docker 用户执行；续费和提醒仍具幂等保护；时间为 `Asia/Shanghai`、币种仅 USDT。

本项目按 [MIT License](LICENSE) 授权。
