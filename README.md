# 抖音直播监控 · v0.2.32.30

Windows 10 / 11 x64 桌面工具。用一个工作台查看多位主播的在线变化、小时榜、礼物和 PK，按主播和时间复盘互动。

[下载 Windows 版](https://github.com/aber-WQ/douyin-live-monitor/releases/tag/v0.2.32.30) · [使用教程](docs/user-guide.md) · [对应源码](https://github.com/aber-WQ/douyin-live-monitor/tree/v0.2.32.30)

## 开始使用

1. 下载带有 Win10-x64 的 ZIP，完整解压到可写目录。登录和人工验证会优先使用本机可用的 Chrome。若没有，点击确认即可从 Google 官方获取独立浏览器，约 206 MiB，无需手动安装。请保持窗口开启。
2. 启动「抖音直播监控.exe」，在工作台点「添加主播」，粘贴直播分享链接。
3. 根据需要单独开启礼物、弹幕和进场采集。登录礼物监控支持 1～5 路。点击主播名查看本场详情。
4. 迁移前先退出程序，备份并复制完整 data 目录。不要双开同一数据库，不要上传 data、导出表格、登录资料或个人截图。

## 本版修复

礼物历史翻页固定首次查询时的入库范围，避免同一时刻的新记录挤入后续页。刷新可查看新入库记录。既有连击的数量仍按真实进度更新。

## 功能与数据范围

- **工作台与榜单**　自定义列、分组、提醒、小时趋势和区间测量。
- **直播复盘**　查看在线峰值、互动速度、PK 回合、贡献榜及礼物历史报表。
- **互动查询**　合并相同弹幕，按发言人查记录，查看已观测进场用户、灯牌与粉丝团点亮排行。

统计仅覆盖实际取得的有效数据。进场样本不代表全量观众，折算金额不代表实际收入。请在有权处理的范围内使用，遵守平台条款和个人信息保护要求。本项目与抖音官方无隶属关系。

## 构建与许可

Windows x64，使用 Python 3.12、Node.js 22.23.5 及项目依赖。安装 requirements-dev.txt，在 frontend 下执行 npm ci，回到根目录执行 python scripts/build_portable.py --check-only 检查。构建时用 --browser-dir 指向本机 Chrome for Testing 158.0.8127.107 目录，--node-exe 指向 node.exe，去掉 --check-only。公开构建排除浏览器。

本项目按 [GNU AGPL v3](LICENSE) 分发，包含 [DouyinLiveWebFetcher](https://github.com/saermart/DouyinLiveWebFetcher) 的协议与签名代码。请保留原有版权、许可和修改说明。分发时提供对应源码；修改后通过网络向用户提供交互服务时，须按许可向这些用户提供对应源码。详见 [第三方声明](THIRD_PARTY_NOTICES.md)。
