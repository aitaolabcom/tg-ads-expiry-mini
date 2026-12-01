# v1.0.8 频道主联系方式测试状态

- 修改范围：频道主私聊设置菜单、SQLite 持久化联系用户名、两阶段提醒的联系按钮 URL。
- 离线回归：`python -m pytest -q tests/test_store.py tests/test_backup.py tests/test_management.py tests/test_announcements.py tests/test_no_channel_ops.py`，**34 项通过**。
- 独立提醒接口 smoke test：使用只实现提醒所需类型的轻量模拟对象，验证旧环境变量后备、设置写入后的即时覆盖、重启读取、D-2/D0新按钮 URL、同阶段去重，**通过**。
- `compileall` 以及更新脚本 `bash -n` 语法检查通过。
- 完整 aiogram Dispatcher 相关新测试已编写，当前构建环境缺少 aiogram，**没有实际运行**。真实 Telegram 客户点击与服务器升级也**尚未验收**。
- 包内不含正式 Bot Token、数据库、客户资料或 `.env`。

# v1.0.6 补充测试报告

- 新功能：已有客户选择、单客户多条广告、没有第二次绑定链接、USDT 价格和北京时间日期、黑名单/未绑定限制、分页、删除后拒绝添加。
- Python 3.13 环境中，选择**不依赖 aiogram 的子集**执行：`34 passed`，其中含3条新增广告数据层测试。
- `python -m compileall -q botapp` 通过。Telegram Dispatcher 相关回归测试已编写，因当前环境没有 aiogram 3.34.0 **未执行**；不能将其视为通过。
- 没有连接生产 Bot、没有运行 Docker 或修改服务器数据库。
- 旧 v1.0.5 的其它测试记录见下方。

# v1.0.5 测试报告（离线）

- 源码 Python 语法编译通过。
- 独立执行 38 项（提醒、SQLite、权限/删除、备份、公告、禁止频道操作）测试通过。提醒相关覆盖 D-2、D0、北京09:00门禁、客户按钮、不同广告隔离、重复点击、旧周期失效、新周期重置、黑名单、旧提醒数据迁移和重启未知送达。
- 当前环境无真实 aiogram 3.34.0 依赖。上述测试中的提醒数据模型使用本地最小模拟接口代替 Telegram 类型，仅验证业务逻辑；已编写实际 Dispatcher 回调回归用例，但未在此执行。
- 真实 Telegram 到期日程和新「不再续费」按钮**尚未现场验证**；发布时应记录实际结果。
- 不自动发帖、编辑频道、置顶、自动收款。
