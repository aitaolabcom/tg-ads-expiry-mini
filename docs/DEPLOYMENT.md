# Docker 部署、维护与故障排查

## 1. 前提

- Ubuntu 24.04 等主流 Linux、Docker Engine 和 `docker compose` 插件。
- 可联网访问 `api.telegram.org`，且 Bot Token 没有被其他服务同时用于 Long Polling。
- Telegram Bot 由 [@BotFather](https://t.me/BotFather) 创建。
- 频道主本人 Telegram **数字 ID** 用作 `OWNER_TELEGRAM_ID`；这不代表客户必须提供 ID。

## 2. 全新安装

```bash
git clone https://github.com/YOUR_GITHUB_USERNAME/tg-ads-expiry-mini.git
cd tg-ads-expiry-mini
cp .env.example .env
chmod 600 .env
mkdir -p data
sudo chown 1000:1000 data
chmod 700 data
nano .env
```

`.env` 必须包含（示意）：

```dotenv
BOT_TOKEN=YOUR_TOKEN_FROM_BOTFATHER
OWNER_TELEGRAM_ID=YOUR_NUMERIC_TELEGRAM_USER_ID
ALLOW_LIVE=YES
```

**切勿将真实 Token 或 `.env` 上传至 GitHub、issue、聊天。** `ALLOW_LIVE=NO` 时会拒绝连接 Telegram。`data/` 只应由 UID 1000 访问。数据库默认位于容器内 `/data/bot.sqlite`，映射到宿主 `./data/bot.sqlite`。

```bash
docker compose --profile live config --quiet
docker compose --profile live build
docker compose --profile live up -d --no-build
docker compose --profile live ps
docker compose --profile live logs --since 5m --tail=30 bot
```

这个 Compose **不映射 80/443 或任何宿主端口**，无需修改 Nginx、aaPanel 或 VPN 配置。根文件系统只读、UID 1000、CPU 0.5核、384 MiB内存、PID 64。部署前请确认这些限制适合你的环境。

## 3. 绑定客户

频道主发送 `/start`，依次选择「新增客户」，输入 `@用户名`（若无则输入备注）、广告名、USDT 价格、`YYYY-MM-DD` 到期日期。机器人返回一次性绑定链接。**该链接必须私聊发给对应客户**。客户点开并按「开始」后，Bot 根据 Telegram 消息中的真实 user ID 自动绑定。

输入 @用户名时会校验账号用户名；但用户名可能变更，届时需重新协商。备注模式不校验接收人的用户名，链接就是领取凭据，严禁公开。链接有效期按源码限制为30天。

## 4. 续费与提醒

- 现实中的付款由频道主自己确认。仅在确认收款后在 Bot 选择续费周期。
- 客户可查看广告到期日和自己的历史记录；**客户不能修改期限或确认续费**。
- 北京时间09:00以后，每5分钟检查一次**2天后到期**和**今天到期**的广告。每个阶段给频道主和已绑定客户各私聊一次（客户黑名单、选择不续费则跳过），在提醒中给客户提供「💬 联系频道主续费」和「🚫 不再续费」两个按钮。
- 如果指定提醒日 Bot 停机或无法联网，重启后不会跨日补发该阶段提醒；网络未知结果不盲目重发。
- 发送超时无法确认是否送达时，不会自动重试，以避免重复通知。

## 5. 日常运维

```bash
docker compose --profile live ps
docker compose --profile live logs --since 10m --tail=100 bot
docker compose --profile live stop bot
docker compose --profile live up -d --no-build
```

`docker compose --profile live stop bot` 不删除数据；不要使用 `down -v`。升级前备份并确认同一 Token 没有其他活跃 Poller。

## 6. 备份与恢复

运行中请用 Python SQLite Backup API 生成一致性快照，不要只复制运行中的数据库主文件：

```bash
mkdir -p backups
python3 scripts/backup.py data/bot.sqlite backups
```

`backups/` 已在 `.gitignore`，但仍应把备份复制到其他安全位置。

恢复时先停止 Bot，再确认要恢复的版本及目标目录。建议在**新的隔离目录**测试备份的完整性及客户数据，再替换正式库。若直接覆盖 SQLite 文件，必须在完全停机后同时处理残留 WAL/SHM；错误恢复可能丢失最近变更，优先使用 SQLite 的恢复/备份 API。

## 7. 故障排查

| 症状 | 先检查 |
| --- | --- |
| `/start` 没反应 | `docker compose --profile live ps` 和最近日志；检查 `ALLOW_LIVE=YES` |
| `409 Conflict` | 同 Token 被其他 Poller 占用；停止旧程序后再启动，**不要清空队列** |
| 存在 Webhook | 先确认 Webhook 原服务不再使用该 Token；本 Bot 不会擅自删除 Webhook |
| 客户收不到提醒 | 客户是否点击绑定链接并启动 Bot、是否屏蔽 Bot、是否在到期前2天或当天北京时间09:00后运行 |
| `Permission denied` | `data` 权限是否为 UID 1000 且可写；不要使用 `chmod 777` |
| 提醒未重发 | 网络未知送达默认不自动重发；查看日志/数据库状态 |
| Docker 构建失败 | 查看 `docker compose --profile live build` 完整错误，不随意修改宿主 Docker 网络或网站 |

## 8. 安全边界

- Bot 不加入广告频道、无需频道管理员身份、不操作广告帖。
- 不储存支付密钥，不提供自动 USDT 收款。
- `.env` 和数据库不能公开；任何人拿到绑定链接都可能尝试认领备注模式的广告。
- 单实例部署；多实例共享 SQLite 不在支持范围内。

## v1.0.3 客户管理与黑名单

频道主 `/start` 菜单分为「新增客户」「客户列表」「广告列表」「即将到期」。

- 在「客户列表」点开客户，可管理该客户名下的全部广告、将账号拉黑或解除，以及删除客户。
- 黑名单以 Telegram 数字账号 ID 为准，**不依赖 @用户名**；陌生人不会获得任何响应。已绑定客户不能通过 Bot 把文字转发给频道主。
- 在「广告列表」选择单条广告，可永久删除该广告及其历史。删除客户会连同其全部广告及历史删除；操作前必须在线备份数据库。
- 当前公开版默认单频道主；Bot 无频道管理权限、无 Web 后台、无客户与频道主聊天中转功能。

### 从 v1.0.2 更新

请先阅读仓库根目录 [UPGRADE.md](../UPGRADE.md)。更新源码前先停止 Bot 并执行 `python3 scripts/backup.py data/bot.sqlite backups`。确保备份保存成功；`data/` 和 `.env` 不要删除、不要提交至 GitHub。


## v1.0.4 一次性客户公告

升级请参阅根目录 `UPGRADE.md`。此功能只在频道主通过预览页确认后发送给数据库中**已绑定且未拉黑**的客户私聊，完全不会访问频道。正文限制 1—2000 字；如每位客户有多个广告，仍然只发送一次。发送任务落盘在 SQLite 中，单次发送约每秒一人，适合服务条款调整、维护安排及续费政策通知，不应用于骚扰性营销。

确认按钮只能使用一次，重复点击不会创建新批次；发送完成前不能同时确认第二条公告。若 Telegram 网络错误造成结果不明，标记为 `unknown` 不会自动重发。容器重启后尚未处理的消息会继续，而正在发送的未知结果会留下记录。点击「停止剩余发送」会取消尚未尝试的收件人；已发送的消息无法撤回。数据库的 `announcements`、`announcement_deliveries` 两张表记录结果，公开 Issue/日志不要泄漏客户账号或公告内容。向客户提供清楚的消息用途说明，并遵守 Telegram 规则。


## v1.0.6：给同一客户新增第二条广告

频道主发送 `/start`，选择「➕ 新增广告」，再选择已有已绑定客户，填写广告名称、USDT 价格、北京时间到期日即可。也可由「客户列表 → 客户详情 → ➕ 为该客户新增广告」进入。客户不需再次点击绑定链接，原 SQLite 数据可直接使用。


## v1.0.8：联系账号在机器人内配置

频道主通过 `/start` →「⚙️ 频道主设置」→「✅ 使用我的 Telegram 账号」，或「✏️ 手动设置联系用户名」来设置，立即保存 SQLite，不需要修改 `.env` 或重启。

如之前在 `.env` 中设置过 `OWNER_CONTACT_USERNAME`，旧配置仍作为升级兼容后备；一旦通过 Telegram 菜单保存设置，就会覆盖旧值。未设置公开用户名时可以使用数字 ID 连接，但可能被隐私设置限制。

升级脚本和异常回滚见根目录 `UPGRADE.md`。

