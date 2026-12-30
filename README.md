# 🧱 API砖家 ZhuanJia

> 本地 AI API 聚合智能路由器（参考 [OmniRoute](https://github.com/cheaper-inference/OmniRoute) 的中文精简增强版）
>
> 把 OpenAI / DeepSeek / Kimi / 智谱 / 通义 / Ollama / 任意中转站聚合到**一个 OpenAI 兼容端点**，
> 内置 25 条免费资源目录（小红书 Dots、书生·端砚、Agnes AI、魔搭、B站免Key、AMD Token Factory、Cohere 等），
> 带智能降级、熔断、用量统计与玻璃拟态中文面板。数据不出本机。
>
> 专治各种 API 不服 —— **一块板砖，拍平所有接口。**

## ✨ 核心特性

- **统一端点**：`http://127.0.0.1:20128/v1`（OpenAI 兼容），任何支持自定义 OpenAI 接口的工具都能接
- **智能路由**：优先级顺序 / 轮询均衡 / 权重随机三种策略；请求失败自动降级到下一候选渠道
- **降级链（别名）**：如 `gpt-4o → [OpenAI/gpt-4o → DeepSeek/deepseek-chat]`，一个模型名背后挂多条链
- **熔断保护**：渠道连续失败自动进入冷却期，路由自动绕开，避免反复撞墙
- **流式透传**：SSE 流式完整支持，流式在首字节前失败也会自动切换渠道
- **🆓 免费资源目录（25 条）**：
  - 大厂免费层：智谱 GLM-4-Flash、硅基流动、魔搭社区、书生·端砚、Gemini、Groq、OpenRouter :free、GitHub Models、NVIDIA NIM、Cerebras、Cloudflare Workers AI、Cohere、OpenCode Zen、Kilo Code、OVHcloud、Aion Labs
  - 限时免费：小红书 Dots（60 RPM/150万 TPM）、Agnes AI 全模态、面壁 MiniCPM、小米 MiMo TTS、腾讯 EdgeOne Makers（月 50 万 Token）、AMD Radeon Cloud Token Factory（每日 pts 重置）
  - 免 Key 公益：哔哩哔哩 Index-Translate、Pollinations、LLM7.io
  - 一键测速（无 Key 只测地址可达）→ 一键添加为渠道；支持自定义条目（可编辑）
- **🌐 在线检索免费资源（手动 + 24h 自动检查，确认才写入）**：点「在线检索最新资源」抓取启用的源，结果缓存并在免费资源页显示
  「上次检索 / 源页面最新更新 / 有 N 条可更新」；**检索源分两类管理**（设置页）：
  📄 网页类（内置适配 [aihot.news/free-tokens](https://aihot.news/free-tokens)、[jidan.si/deals/free-api](https://jidan.si/deals/free-api)，也支持 JSON 目录接口）与
  🐙 GitHub 订阅类（`awesome-freellm-apis`、`FREE-LLM-API-Provider` 中文清单；支持粘贴仓库地址自动转 raw + jsDelivr 镜像兜底）。
  每个源可单独启用/检测/删除/添加；与已有条目匹配且额度或核实日期不同时默认不勾选，勾选「更新已有」后只改白名单字段（额度/备注/入口/核对日期/类别），不产生重复条目。
  打开免费资源页时若距上次检索 >24h 会在后台静默检查一次（只更新缓存与角标，不自动改目录；可在设置关闭）
- **Key 加密存储**：渠道上游 Key 使用 Windows DPAPI 按登录用户加密落盘（旧明文配置自动一次性迁移）；旧配置自动升级为 Key 池格式
- **Key 池轮换**：单渠道可填多把 Key，自动轮换；401/403/429 时自动换下一把，多账号免费额度叠加
- **余额查询**：OpenRouter / DeepSeek / 硅基流动渠道一键查上游余额（渠道行「余额」按钮），其他服务商友好提示暂不支持
- **管理端加固**：面板登录连续失败 5 次锁定 60 秒；Key 校验恒定时间比较；管理令牌 12 小时过期
- **主窗口模式**：打开软件即自动运行服务，**关闭窗口即完全退出**；可勾选"最小化到托盘"驻留后台、"启动时不显示主窗口，只显示托盘图标"随登录静默驻留；主窗口含今日用量微缩仪表
- **用量统计**：每次请求记录渠道 / 模型 / 延迟 / Token，仪表盘图表展示
- **获取模型 / 实测验证**：渠道弹窗一键拉取上游真实模型列表（接口带价格标记时自动识别免费模型，支持关键词过滤勾选）；对已填模型批量 1-token 实测（并发 5、上限 30 个），标出可用/不可用与延迟，一键仅保留可用项
- **在线测试**：Playground 流式对话，实时显示"走了哪个渠道"
- **本机优先**：默认只监听 127.0.0.1，数据全在本地

## 📦 安装方式

| 方式 | 文件 | 说明 |
| --- | --- | --- |
| 安装程序 | `ZhuanJia-Setup-1.2.1.exe` | 装到 Program Files，带开始菜单 / 桌面快捷方式 / 卸载器 |
| 便携版 | `ZhuanJia-Portable.exe` | 单文件双击即用，不写注册表，配置存 exe 旁 `data/`，拷走即用 |

> 📖 **图文操作使用文档**：[docs/使用文档.html](docs/使用文档.html)（14 章节 + 走查截图 + 10 条 FAQ，浏览器直接打开；截图在同目录 ux/ 子文件夹，整包拷贝不影响阅读）

> 旧版「智汇路由 SmartRoute」的配置会自动迁移到新版（`%APPDATA%\SmartRoute` → `%APPDATA%\ZhuanJia`）。

## 🚀 三步上手

1. **添加渠道**：主窗口 → 打开管理面板 → 渠道管理 → 添加渠道 → 选预设服务商 → 填 API Key 和模型名
   （想白嫖？到「🆓 免费资源」页测速通过后一键添加）
2. **（可选）配降级链**：路由规则 → 新建规则，把常用模型名映射到多个渠道
3. **接入客户端**：

```txt
Base URL:  http://127.0.0.1:20128/v1
API Key:   面板「API Keys」页生成的 sk-zj-... 密钥
模型名:    渠道中声明的模型 / 路由规则别名 / auto（按优先级轮询全部渠道）
```

curl 自测：

```bash
curl http://127.0.0.1:20128/v1/chat/completions ^
  -H "Authorization: Bearer sk-zj-xxxx" ^
  -H "Content-Type: application/json" ^
  -d "{\"model\":\"auto\",\"messages\":[{\"role\":\"user\",\"content\":\"你好\"}]}"
```

## 🖥️ 程序运行形态（v1.1 新）

- **主窗口模式**（默认）：双击打开 → 弹出主窗口，服务自动运行；**关闭窗口 = 完全退出服务**
  - 可勾选「关闭窗口时最小化到托盘（服务继续运行）」→ 关窗后驻留托盘，托盘右键可恢复/退出
  - 可勾选「启动时不显示主窗口，只显示托盘图标」（管理面板设置页 / 主窗口勾选项均可）→ 启动即驻留托盘，服务照常自动启动
- **后台模式**：`ZhuanJia.exe --headless`（无窗口纯后台，适合服务器/计划任务）
- 主窗口内可随时「启动服务 / 停止服务 / 打开管理面板 / 开机自启」

## 🆓 免费资源目录（核对日期 2026-12-30，以各官网为准）

| 类型 | 服务 | 免费内容 |
| --- | --- | --- |
| 免费层 | 智谱 BigModel | GLM-4-Flash / 4.7-Flash 完全免费 + 新人 2000 万 Tokens |
| 免费层 | 硅基流动 | 免费模型 ¥0 + 注册送 ¥16（部分需实名） |
| 免费层 | 魔搭社区 | 每日 2000 次免费调用，6 万+ 模型 |
| 免费层 | 书生·端砚 | 测试期每月送墨点，可调 DeepSeek/GLM/Qwen |
| 免费层 | Google Gemini | AI Studio 免费层（国内需代理） |
| 免费层 | Groq | 全模型免费，约 30 RPM，按模型叠加 |
| 免费层 | OpenRouter | :free 模型 20 RPM / 50 次/天 |
| 免费层 | GitHub Models | ~15 RPM / 150 次/天，按模型独立 |
| 免费层 | NVIDIA NIM | 免费调用，约 40 RPM |
| 免费层 | Cerebras | 免费层约 30 RPM，极速推理 |
| 免费层 | Cloudflare Workers AI | 日 1 万 Neurons |
| 限时免费 | 小红书 Dots | dots3-note-prev，60 次/分、150 万 Token/分 |
| 限时免费 | Agnes AI | 文本/图片/视频模型免费（中国站） |
| 限时免费 | 面壁 MiniCPM | OCR / V4.7 系列限时免费 |
| 限时免费 | 腾讯 EdgeOne Makers | 月 50 万 Token（网关地址登录控制台获取） |
| 限时免费 | 小米 MiMo | TTS/声音克隆限免 |
| 免 Key | 哔哩哔哩 Index-Translate | 免注册免 Key，图文翻译 |
| 免 Key | Pollinations | 免注册直接调用 ⚠️ 不稳定 |
| 免 Key | LLM7.io | 可匿名调用，免费 Key 仅提升限速 |
| 限时免费 | AMD Radeon Cloud Token Factory | 每日 00:00（北京时间）重置 pts 额度，约 20 RPM/账号 |
| 免费层 | Cohere | Trial Key 免费层（约 20 RPM），256K 上下文 |
| 免费层 | OpenCode Zen | 免信用卡，约 9 个 free 模型 |
| 免费层 | Kilo Code | 免信用卡，约 16 个免费模型，约 200 次/小时 |
| 免费层 | OVHcloud AI Endpoints | 约 8 个免费模型，匿名约 2 RPM |
| 免费层 | Aion Labs | 约 15 RPM / 每天 2 万 Token |

## ⚙️ 数据与配置

| 内容 | 安装版 | 便携版 |
| --- | --- | --- |
| 配置文件 | `%APPDATA%\ZhuanJia\config.json` | exe 同目录 `data\config.json` |
| 请求日志 | `%APPDATA%\ZhuanJia\logs.db` | `data\logs.db` |
| 运行日志 | `%APPDATA%\ZhuanJia\logs\` | `data\logs\` |

卸载程序不会删除 `%APPDATA%\ZhuanJia\`（保留你的渠道配置与日志）；便携版直接删整个目录即可。

## 🛠️ 从源码运行 / 构建

```bash
pip install -r requirements.txt
python -m backend.main            # 主窗口模式
python -m backend.main --headless # 后台模式

# 打包（一键）
powershell -ExecutionPolicy Bypass -File build_exe.ps1

# 或分步
pyinstaller --onefile --noconsole --name ZhuanJia-Portable --icon assets/zhuanjia.ico \
  --add-data "dashboard;dashboard" --add-data "assets;assets" \
  --collect-all uvicorn --collect-all pystray run.py
pyinstaller --onedir  --noconsole --name ZhuanJia --icon assets/zhuanjia.ico \
  --add-data "dashboard;dashboard" --add-data "assets;assets" \
  --collect-all uvicorn --collect-all pystray run.py
ISCC.exe installer\ZhuanJia.iss
```

## ✅ 测试

```bash
python -m unittest tests.test_unit -v   # 核心逻辑单元测试（55 项：路由策略/熔断状态机/加密/余额解析/搜索解析器）
python tests/smoke_test.py              # 端到端冒烟：转发/鉴权/流式/降级/熔断/Key池/余额/备份/免费目录（49 项断言）
python tests/stress_test.py             # 稳定性压测：递增并发 + 故障注入浸泡 + 内存采样（快速档约 4 分钟）
python tests/stress_test.py --long      # 完整档：浸泡 30 分钟
```

压测量化报告生成于 `docs/STRESS_REPORT.md`。

## 📁 项目结构

```
backend/        # FastAPI 服务 + 路由引擎 + 上游调用 + 存储 + 主窗口 + 托盘
dashboard/      # 中文管理面板（玻璃拟态 SPA，Chart.js 本地化，离线可用）
installer/      # Inno Setup 安装包脚本 (ZhuanJia.iss)
tests/          # mock 上游 + 冒烟测试
scripts/        # 图标生成等构建辅助
assets/         # 应用图标
```

## 🔒 安全说明

- 默认仅监听 `127.0.0.1`，局域网设备无法访问；如需共享请在设置中改为 `0.0.0.0` 并**务必开启 API Key 鉴权与面板口令**
- 面板管理口令默认未设置（本机使用免登录），设置后打开面板需输入口令
- 免 Key 公益接口请求内容可能被第三方记录，敏感数据勿用

---

**API砖家 ZhuanJia** · 公众号「板砖拍鬼子」出品 · 一块板砖，拍平所有接口 🧱
