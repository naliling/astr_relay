# astr接力

> 两个站点的对话模型，一天里自动接力。

![version](https://img.shields.io/badge/version-0.1.0-2f6f7e) ![astrbot](https://img.shields.io/badge/AstrBot-%3E4.27.5-2f6f7e) ![license](https://img.shields.io/badge/license-MIT-2f6f7e) [![repo](https://img.shields.io/badge/GitHub-astr__relay-2f6f7e)](https://github.com/naliling/astr_relay)

## 一句话看懂

AstrBot 的每一次对话请求，该由哪个已配置的对话模型来回答——astr接力自动决定。按当日用量分账，谁用超了下一棒交给另一个，等额时严格交替。装上即用。

<details>
<summary><b>安装</b></summary>

要求 AstrBot `>4.27.5`。在 AstrBot 插件页面通过仓库地址 `https://github.com/naliling/astr_relay` 安装，或下载 Release 里的 zip 上传。装上即生效，默认配置即可用，不需要发任何指令。

</details>

## 它只做一件事

| 做 | 不做 |
| --- | --- |
| 决定每次对话用哪个已配置的 chat 模型 | 不接管语音、识图、向量、上下文压缩 |
| 自动发现模型，每 10 分钟跟随你在 AstrBot 里改的顺序 | 不改 AstrBot 的设置，不写别的插件的数据 |
| 按对话模型记账：请求数、输入/输出 token、失败数 | 配置项与面板里没有选模型、改权重的入口 |

<details>
<summary><b>它怎么轮换</b></summary>

- 自动把 AstrBot 里所有 chat 类型的 provider 纳入池子，身份只认 provider_id，同名模型不会合并。
- 每次选模型看当日用量：谁欠得更多给谁（赤字轮换）；两个模型等额时严格 A→B→A→B。
- 遇到限流或余额不足，立刻冷却并临时降权，冷却到期自动回池。
- 带图请求只挑声明了视觉能力的模型；上下文装不下的不参与本次竞争。
- 选完还会校验一次该模型是否还在：不在就当场重新同步再选，仍不在就交回宿主默认模型。

</details>

<details>
<summary><b>装完会发生什么</b></summary>

1. 插件扫描 AstrBot 已配置的 provider，把 chat 类型的放进池子。
2. 下一次对话请求开始，自动按当日用量分配，无需重启、无需指令。
3. 停用插件，立刻回到你原来的对话模型，不留任何状态。

</details>

<details>
<summary><b>怎么确认它真的在轮换</b></summary>

打开插件面板（只读）：

- 顶部：今日请求、实测 token、估算 token、失败数、池中模型数与今日增减。
- 中间：每个模型的今日请求与 token、目标占比与实际占比（竖线是目标）、较上次巡检的增量。
- 底部：事件流——入池、出池、顺序变化、冷却与失败。

</details>

<details>
<summary><b>文件都在哪</b></summary>

数据目录：plugin_data/astr_relay/

| 文件 | 写什么 |
| --- | --- |
| state.json | 上次巡检的池快照、顺序、计数基线与增减 |
| ledger/YYYY-MM-DD.json | 当日按模型 / bot 的请求数、输入、输出、估算、失败数 |
| changes.jsonl | 每次入池、出池、顺序变化的流水（带当日消耗） |

插件配置（_conf_schema.json）只有三个开关：总开关、日切小时、额度保护。没有选模型的项。

</details>

<details>
<summary><b>出问题怎么查</b></summary>

- 面板里某模型标“冷却”：等待 N 秒后自动回池，无需处理。
- “未受控请求”计数上涨：有插件绕开了对话管道直接调用模型，那一部分不归 astr接力管。
- 模型不透传 usage 时，用量记在“估算 token”一列，不混进实测。
- 宿主关掉了 call_request_hook 时计数会降级，面板会标出来。

</details>

<details>
<summary><b>与 AstrBot 原生回退的关系</b></summary>

astr接力只决定首选模型；选完之后，AstrBot 自带的“异常重试次数 / 回退对话模型”照常生效，两者叠加、互不替代。

</details>

<details>
<summary><b>变更记录</b></summary>

### 0.1.0

- 首个版本：自动建池、赤字轮换、等额严格交替、冷却与恢复、按对话模型记账、10 分钟巡检、只读面板。

</details>
