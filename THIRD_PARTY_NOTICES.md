# 第三方代码及许可 · v0.2.32.30

本项目为独立实现与上游组件的组合，按 GNU Affero General Public License v3 发布，许可全文见 LICENSE。保留上游权利人的版权、许可及免责说明，不提供担保。公开发行整理日期 2026-12-27，修改范围为项目集成、分发脚本及文档。对应源码随包提供。

## DouyinLiveWebFetcher

- 源仓库：https://github.com/saermart/DouyinLiveWebFetcher
- 参考版本：40a904bdb0561a5a9c958a95634a29681cc4fbf4
- 许可：AGPL-3.0（上游 LICENSE 随源码保留）
- 复制的文件：`live_monitor/vendor/douyin_proto.py`、`sign.js`、`a_bogus.js`。
- 协议原文件：`live_monitor/vendor/douyin.proto`，与生成文件对应。
- 调整：使用独立 Node vm 执行签名，避免原项目的 mini_racer 在中文 Windows 路径下的原生库问题；采集、数据库、登录和 UI 为本项目实现。

## 其他技术参考

下列项目用于核对协议字段、展示语义或请求路径，引用资料不表示取得平台商标、内容、图片或服务的授权。

- https://github.com/kscript/douyin-rank
- https://github.com/Johnserf-Seed/f2
- https://github.com/cv-cat/DouYin_Spider
- https://github.com/washls/douyin-live-monitor
- https://github.com/skmcj/dycast
- https://github.com/chuanyue98/douyin-live-toolkit
- https://github.com/Remember-the-past/douyin_proto
- https://github.com/jijiang2333/DY778
- https://github.com/qianzhu123/douyin
- https://github.com/cxxsheng/TiktokSource
- https://github.com/opedium/douyin-live-proto

## 依赖许可

本公开包不分发 Chrome，浏览器由用户自行安装或确认后从 Google 官方直接下载并受其服务条款约束。其余随附依赖各自适用原许可，详见包内 licenses 及各组件声明。

- CPython 3.12：PSF License；随 PyInstaller 的运行时许可一并保留。
- PyInstaller 6.22.3：GPL with bootloader exception。
- Node.js 22.23.5：MIT 及其附带第三方许可，见 `licenses/node-LICENSE`。[Node.js 官方发行说明](https://nodejs.org/en/blog/release/v22.23.5)
- React / React DOM：MIT。
- Apache ECharts：Apache-2.0；zrender：BSD-3-Clause；tslib：0BSD。
- Bootstrap Icons：MIT。
- FastAPI、Uvicorn、Requests、betterproto、websockets、websocket-client 等：详见 `requirements.txt` 与便携版 `licenses/python` 中保留的发行包许可。
