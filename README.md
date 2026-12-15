# astr接力

<p align="center"><img src="logo.png" width="132" alt="astr接力 logo" /></p>

> 每个配置文件的主模型与第一个回退模型，按设定规则轮流上场。

![version](https://img.shields.io/badge/version-1.1.5-2f6f7e) ![astrbot](https://img.shields.io/badge/AstrBot-%3E4.27.5-2f6f7e) ![license](https://img.shields.io/badge/license-MIT-2f6f7e) [![repo](https://img.shields.io/badge/GitHub-astrbot__plugin__astr__relay-2f6f7e)](https://github.com/naliling/astrbot_plugin_astr_relay)

<details>
<summary><b>安装</b></summary>

要求 AstrBot `>4.27.5`。在 AstrBot 插件页面通过仓库地址 `https://github.com/naliling/astrbot_plugin_astr_relay` 安装，或下载 [Release](https://github.com/naliling/astrbot_plugin_astr_relay/releases) 里的 zip 上传。装上即生效，默认配置即可用（按次模式，每模型 25 次），不需要发任何指令。

</details>

## 一句话看懂

AstrBot 里每个配置文件（Profile）都在「主对话模型 ↔ 回退对话模型的第一个」之间自动接力：模型轮换按回退对话模型的第一个切换，当那个到达设定次数（或 Token / 时间 / 天数）后换回主模型。装上即用，面板按配置文件分区展示谁用了哪些模型。

## 它只做一件事

| 做 | 不做 |
| --- | --- |
| 按当前配置文件的主对话模型 + 回退对话模型第一个轮换 | 不接管语音、识图、向量、上下文压缩 |
| tok / 次 / 时分 / 天 四种模式，默认按次每 25 次切换 | 不改 AstrBot 的设置，不写别的插件的数据 |
| 按配置文件 / bot / 模型记账，面板按配置文件分区展示 | 配置项与面板里没有选模型、改权重的入口 |
| 每 10 分钟跟随你在 AstrBot 里改的模型配置 | 不改动你的配置文件内容 |

<details>
<summary><b>它怎么轮换</b></summary>

- 每个配置文件各自一个池子：`[主对话模型, 回退对话模型的第一个]`，去重。其余回退项不参与轮换。
- 模型轮换按回退对话模型的第一个切换；当它到达设定次数（或 Token / 时间 / 天数）后换回主模型，来回循环，不是硬上限，不会把两边都用完后就不回答。
- 五种模式（在插件配置里切换）：

| 模式 | 含义 | 默认 |
| --- | --- | --- |
| 次 `count` | 每个模型连续服务 N 次后换另一个，来回循环 | **N = 25**（默认模式） |
| tok `tokens` | 当前模型本块累计消耗达到 N Token 后换另一个 | 1,000,000 |
| 时分 `time` | 每 N 分钟在两者间切换一次，从每日日切时刻起算 | 360 分钟（6 小时） |
| 天 `day` | 每 N 天在两者间切换一次 | 1 天 |
| deepseek `deepseek` | DeepSeek 官方峰时（北京时间工作日 09:00–12:00、14:00–18:00）改用备用模型，谷时用 deepseek 省一半；自动按 provider_id 识别 | 新增模式 |

- 按次 / 按 Token 模式在每日日切（默认 0 点）时计数清零并回到主模型；时分模式从日切时刻重新计时；天模式从首次启用该配置文件的那天起每 N 天切换；deepseek 模式按官方峰谷自动切，峰时避开 deepseek，周末与谷时用 deepseek。
- 主模型留空时按宿主规则取默认（第一个 chat 模型）；回退第一个为空、与主模型相同或不存在时，池子退化成单模型，保证仍能用。
- 遇到限流或余额不足立刻冷却并临时让位给池内另一个；普通错误连续 3 次后指数退避冷却，到期自动回池。
- 带图请求优先挑声明了视觉能力的模型；上下文装不下的不参与本次选择。
- 选完还会校验一次该模型是否还在：不在就当场重新同步再选，仍不在就交回宿主默认模型。
- 你在 AstrBot 里改主模型、回退模型或顺序后，下一次对话请求就跟随；每 10 分钟还会对一次账。

</details>

<details>
<summary><b>装完会发生什么</b></summary>

1. 插件读取宿主所有配置文件及其主对话模型 / 回退对话模型，为每个配置文件建好模型池。
2. 下一次对话请求开始，按该会话实际所属的配置文件和轮换模式自动选模型，无需重启、无需指令。
3. 停用插件，立刻回到你原来的对话模型，不写入任何状态。

</details>

<details>
<summary><b>怎么确认它真的在轮换</b></summary>

打开插件面板（只读）：

- 打开时播放 3 秒开屏动画（logo 弹入 + 旋转光环 + 进度条），2.4 秒起淡出、3 秒移除，不受系统「减少动态效果」影响；面板各分区的入场过渡动画也始终播放。
- 顶部：今日请求、实测 token、估算 token、失败数、配置文件数。
- **配置文件分区**：每个配置文件一块，列出所有配置文件（包含今日零消耗的）。显示主模型与回退第一个、当前接力到的模型、本块已用次数 / 剩余切换次数（或距下次切换时间）、今日按模型的消耗、每个 bot 的消耗分栏，以及该配置文件下的冷却状态。
- 各对话模型今日用量：全体模型汇总。
- 底部：事件流（入池、出池、顺序变化、切换、冷却与失败），每条带配置文件名标签。
- 事件流标题右侧「导出 CSV」下载 `astr-relay-YYYY-MM-DD.csv`（UTF-8 带 BOM，Excel 可直接打开）：含全局汇总、配置文件汇总、配置文件 × 模型、配置文件 × Bot × 模型、全局模型五类记录，列为调用次数、输入未缓存 / 缓存 Token、输出 Token、精确 Token 合计、估算 Token、失败次数与冷却剩余秒。

</details>

<details>
<summary><b>配置项</b></summary>

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enable` | true | 总开关 |
| `day_reset_hour` | 0 | 每日日切小时（0–23） |
| `quota_guard` | true | 限流 / 余额不足冷却保护 |
| `rotate_mode` | `count` | `count` 按次（默认）/ `tokens` tok / `time` 时分 / `day` 天 / `deepseek` 省钱避峰 |
| `rotate_count` | 25 | 按次模式：每个模型连续多少次后切换（1–100000） |
| `rotate_tokens` | 1000000 | tok 模式：达到多少 Token 后切换 |
| `rotate_minutes` | 360 | 时分模式：每隔多少分钟切换 |
| `rotate_days` | 1 | 天模式：每隔多少天切换 |

配置页会按当前 `rotate_mode` 只显示对应的模式参数（`condition`），其余三个模式参数自动隐藏，避免同时展示导致误配。

没有选模型的配置项；模型永远来自当前配置文件的主模型与回退第一个。

</details>

<details>
<summary><b>文件都在哪</b></summary>

数据目录：`plugin_data/astr_relay/`

| 文件 | 写什么 |
| --- | --- |
| state.json | 各配置文件模型池的轮换进度（当前模型、本块次数 / Token、锚定日）、上次巡检基线与增减 |
| ledger/YYYY-MM-DD.json | 当日按配置文件 / bot / 模型的请求数、输入、输出、估算、失败数 |
| changes.jsonl | 每次入池、出池、顺序变化的流水（带当日消耗） |

</details>

<details>
<summary><b>出问题怎么查</b></summary>

- 面板里某模型标“冷却”：等待 N 秒后自动回池，无需处理。
- 某个配置文件显示“主模型 → 回退第一个：无”：该配置文件没有配置回退模型，按单模型运行直到你配置回退。
- 模型不透传 usage 时，用量记在“估算 token”一列，不混进实测。
- 宿主关掉了 call_request_hook 时计数会降级，面板会标出来。
- 启动补账：AstrBot 4.30+ 读取 `chat_request_stats`，旧版回落 `provider_stats`；按持久化活跃水位只补离线期间的今日数据，重复重启不重复计。

</details>

<details>
<summary><b>与 AstrBot 原生回退的关系</b></summary>

astr接力只决定首选模型；选完之后，AstrBot 自带的“异常重试次数 / 回退对话模型”照常生效，两者叠加、互不替代（原生回退只在请求失败时兜底，astr接力负责正常情况下的轮流接力）。

</details>

<details>
<summary><b>变更记录</b></summary>

见 [CHANGELOG.md](CHANGELOG.md)。

</details>

## 问题反馈与贡献

- **问题反馈**：到 [GitHub Issues](https://github.com/naliling/astrbot_plugin_astr_relay/issues) 提一个 issue。为了能快速定位，请带上：涉及的配置文件名（如默认配置文件 / 某 bot 名）、模型 provider id（如 `gemini/gemini-3.5-flash-lite`）、当前轮换模式与阈值、复现步骤，以及事件流标题右侧「导出 CSV」下载的对账文件（里面没有 API Key）。日志里带 `[astr接力]` 的报错也一并发上。
- **功能建议**：同样发到 Issues，并说明你现在是怎么用的、卡在哪里——比直接说“加个功能”更容易做对。
- **贡献代码**：Fork 本仓库，从 `main` 拉分支改完提交 PR（[Pull Requests](https://github.com/naliling/astrbot_plugin_astr_relay/pulls)）。
  - 跑测试：`cd plugins/repo_relay && python -m pytest tests -q`（仅依赖 Python 标准库和 pytest，不需要真机 AstrBot）。
  - 动了版本号的话，同步改 `metadata.yaml` 的 `version`、`relay/__init__.py` 的 `__version__`、`CHANGELOG.md` 的标题三处；更新日志用 [Keep a Changelog](https://keepachangelog.com/) 格式（Added / Changed / Fixed / Removed），不写空节、不堆 git 日志。
  - 不要提交 `__pycache__`、`data/`、pytest 缓存。
  - 涉及轮换 / 记账行为改动请补测试并在 PR 里附上实际测试结果。

## 许可

[MIT](LICENSE) © 娜莉灵

## 致谢

- [AstrBot](https://github.com/AstrBotDevs/AstrBot) —— 让这一切成为可能的框架。
- 所有提 issue、报 bug、写 PR 的人 —— 真正把插件在别人的机器上磨好用的是你们。
