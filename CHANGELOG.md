# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.1.5] - 2026-12-15

### Added

- **新增第五种轮换模式 `deepseek`（省钱避峰）。** 改动：轮换模式枚举从四种扩到五种（tokens/count/time/day/deepseek）；`_conf_schema.json` 的 `rotate_mode` 增加 `deepseek` 选项和标签；`relay/policy.py` 新增 `is_deepseek_provider()`、`is_deepseek_peak()`、`deepseek_next_switch_seconds()`，并在 `_compute_index()` 与 `describe()` 中支持该模式。行为：DeepSeek 官方峰时（北京时间周一至周五 09:00–12:00、14:00–18:00，即 UTC 01–04、06–10）自动改用池内非 deepseek 模型，谷时（含全部周末）用 deepseek 享受半价。识别：provider_id 或模型名含 `deepseek` 即自动判定，不新增任何选模型配置项。原因/需求：用户要求加 deepseek 模式并避开 1–5 工作日峰谷、保证实用性。理由：DeepSeek 官方错峰价恰好是高峰的一半，按官方峰谷自动切换能直接省钱；固定用 UTC 判定、不读系统时区，避免用户机器时区不同导致切换错位。边界：不做中国法定节假日表——节假日若落在工作日高峰段会走备用模型，只是少省一点，不影响避峰目标且零依赖；池内无 deepseek 或无备用模型时退化为单模型/保持主模型，保证永远能用；峰/谷切换倒计时显示在面板。此模式为新增选项，默认模式仍是 count，不改动已有四种模式和任何用户配置。

### 测试

- 全量 `python -m pytest tests -q`：**68 passed（RAN 68 / FAIL 0 / ERR 0）**，compileall 通过。
- 新增 deepseek 模式 5 条回归：provider_id/模型名识别、官方峰谷 UTC 判定（含周末全谷）、峰时用备用/谷时用 deepseek、deepseek 在备用位的反向池、无 deepseek 时保持主模型退化。
## [1.1.4] - 2026-12-14

### Fixed

- **面板与 3 秒开屏动画恢复实际播放。** 改动：移除 `views/panel/index.html` 的 `@media (prefers-reduced-motion: reduce)` 规则，不再把 `.anim`、`.intro`、`.intro-inner`、`.intro-logo`、`.intro-ring`、`.intro-bar i` 的 `animation` 设为 `none`；开屏的 logo 弹入、旋转光环、3 秒进度条、2.4 秒淡出和面板分区入场过渡均按原关键帧播放。原因：1.1.3 为解决“没有开屏”只保留了静态遮罩，当系统/浏览器开启「减少动态效果」时整段动画被关闭，表现为“有开头没动画”。理由：面板的开屏与过渡就是该功能的核心呈现，按用户要求始终播放完整动画。边界：仅移除这段动画禁用规则，时间线（2.4 秒淡出、3 秒移除）与只读面板、数据、导出逻辑不变。

### 测试

- 全量 `python -m pytest tests -q`：**63 passed（RAN 63 / FAIL 0 / ERR 0）**。
- 完整性测试新增断言：面板不含 `prefers-reduced-motion` 与 `animation:none`，保留 introIn/logoPop/spin/introBar 关键帧，防止再次退化成静态遮罩。

## [1.1.3] - 2026-12-14

### Fixed

- **面板数据与「导出 CSV」在真实宿主恢复可用。** 改动：`views/panel/index.html` 通过宿主 bridge 调用的端点统一加 `panel/` 前缀（`panel/overview`、`panel/events`、`panel/export`）。原因：宿主 `PluginViewPage` 把插件名与 endpoint 直接拼成 `/api/v1/plugins/extensions/{pluginName}/{endpoint}`，旧前端传 `overview` 时请求落在 `/overview`，与后端注册的 `/panel/overview` 不匹配，宿主返回“未找到该路由”，面板读取失败，导出按钮即使显示也下载不到文件。理由：后端路由与直接访问路径保持 `/panel/...`，由前端统一前缀，且宿主 bridge 允许带 `/` 的 endpoint。边界：只改前端请求端点；直接访问 `/panel/export` 路径保持不变。
- **3 秒开屏动画在系统开启「减少动态效果」时也保留展示。** 改动：移除 reduced-motion 媒体查询里的 `.intro{display:none}`，保留 3 秒遮罩，仅关闭装饰动画。原因：旧样式在系统关闭动画时把开屏层彻底隐藏，看起来像没有开屏动画。理由：明确要求 3 秒开屏，减少动态效果应只弱化动效，而不是删除整个开屏入口。边界：不再播放旋转 / 进度条动画，3 秒后仍由原 JS 移除遮罩。
- **AstrBot 4.30+ 的错误响应重新触发失败计数与 429 冷却。** 改动：`relay/router.py` 新增 `on_agent_done` 处理并加 `RESPONSE_KEY` 去重；`on_llm_response` 对 `role=="err"` 跳过估算 Token；`main.py` 在宿主提供 `filter.on_agent_done` 时注册钩子。原因：4.30.3 原生运行时错误响应只触发 `OnAgentDoneEvent`，不走 `OnLLMResponseEvent`，旧逻辑收不到，失败数恒 0、`quota_guard` 失效。理由：只处理 `role=="err"` 的 AgentDone 补记，普通回复仍由 `OnLLMResponseEvent` 记账；同一事件用 `RESPONSE_KEY` 防重，兼容旧版两条事件都触发的宿主。边界：旧版宿主同时触发时只记一次；错误响应不产生估算 Token，也不触发按 Token 轮换；正常回复仍只由 `OnLLMResponseEvent` 记录用量。
- **同一天重启、重载、重复补账不再重复累计。** 改动：`relay/ledger.py` 在日账里持久化 `watermark`（最近一次记账或存活的活跃时间），启动补账只合并 `(watermark, started_at)` 之间的宿主行；`terminate()` 关闭时落盘水位；旧 1.1.2 当天账本没有水位时本次跳过补账，避免重复。原因：旧 `backfill` 仅过滤 `created_at >= started_at`，新实例的 `started_at` 晚于上次运行全部实时记录，重载后会把当日宿主行整批再加一遍。理由：用持久化活跃水位区分“上次已实时记账”和“离线期间漏记”；旧账本缺水位，宁可跳过这一次补账也不重复累计。边界：崩溃前最后一条已实时记账但尚未完成写入水位的请求行，极端情况下仍可能被补账一次；当天正常停止 / 重载按 `terminate()` 写水位精确衔接。新增 `watermark` 字段只写入当日 ledger JSON，不改变已有统计字段与 30 天清理规则；旧账本不需要手工迁移。
- **补账与实时的 Bot 统计统一。** 改动：`router.bot_of()` 统一返回平台实例配置 id（如 `露娜`），不再拼接 `#self_id`。原因：补账从 `umo` 只拿得到 `platform_id`，实时路径返回 `露娜#12345`，同一个 bot 被拆成两栏。理由：umo 首段与事件 `get_platform_id()` 一致，统一口径后两路数据合并。边界：平台 id 缺失时才退回 `self_id`；不改变 bot 配置本身。

### Changed

- **配置页只显示当前轮换模式对应的参数。** 改动：`_conf_schema.json` 给 `rotate_count`、`rotate_tokens`、`rotate_minutes`、`rotate_days` 分别加 `condition`，值分别为 `{"rotate_mode":"count"}`、`{"rotate_mode":"tokens"}`、`{"rotate_mode":"time"}`、`{"rotate_mode":"day"}`。原因：四个模式参数同时展示会让用户误以为需要同时配置。理由：AstrBot 4.30.3 配置表单原生支持字段级 `condition`，按 `rotate_mode` 动态显示当前项。边界：所有键名、默认值、范围保持不变，旧配置自动可用；条件只影响表单显示，不读取或改写已保存的值。
- **插件支持平台只显示 OneBot。** 改动：`metadata.yaml` 的 `support_platforms` 仅保留 `aiocqhttp`，移除 `qq_official`。原因：显示 QQ 官方会让用户以为插件局限或需要官方机器人平台。理由：本次只展示 OneBot；插件实际按对话模型轮换，不限制其他平台使用。边界：仅元数据展示变化，不改变运行逻辑。

### 测试

- 全量 `python -m pytest tests -q`：**63 passed（RAN 63 / FAIL 0 / ERR 0）**。
- 新增回归：ledger 水位重启幂等与旧账本跳过补账；面板 / 配置 / 版本 / 平台元数据 / 钩子接线静态断言；错误响应经 `on_agent_done` 只记一次且不写估算 Token、重复 `on_llm_response` 不重复记账、bot 键统一、生命周期注册与停用 close。

## [1.1.2] - 2026-12-14

### Fixed

- **卸载、重载、覆盖安装插件不再报 500 `Internal server error`，修掉“旧版删不掉、新版装不上”的死锁。** 改动：`terminate()` 改为调用新增的 `relay/lifecycle.py::stop_task()`——先把 `_task` 取走并把 `self._task` 置 `None`，再 `cancel()` 并 `await`，显式捕获 `asyncio.CancelledError`（同时保留对普通异常的处理）。原因：Python 3.12 的 `asyncio.CancelledError` 继承自 `BaseException`，旧的 `except Exception: pass` 抓不到 `await self._task` 抛出的取消异常，它从 `terminate()` 冒到宿主 `star_manager._terminate_plugin()`，把当前 dashboard 请求的任务一并取消；Starlette 中间件随后抛 `RuntimeError: No response returned.`，被 dashboard 兜底成 500 `Internal server error`。宿主卸载、重载、覆盖安装插件都会先调用 `terminate()`，所以表现为 0.1.0 卸载不掉、1.1.1 上传安装失败并回滚。理由：取消的是插件自己的巡检任务，取消结果本身就是正常收尾，应当吞掉；`_task` 在 `await` 前清空，重复调用也安全。边界：只改 `terminate()` 的收尾行为，不影响巡检、选模型与面板；未创建过后台任务时 `stop_task(None)` 直接返回。

### 测试

- 全量 `python -m pytest tests -q`：**56 passed（RAN 56 / FAIL 0 / ERR 0）**。
- 新增 `tests/test_lifecycle.py` 5 条：取消中的任务不再向外抛 `CancelledError`、`None` 任务直接返回、已结束任务/子任务抛普通异常时正常收尾、子任务自己吞取消并返回时正常收尾、真实 `AstrRelayPlugin.terminate()` 干净返回且 `_task` 归零。

## [1.1.1] - 2026-12-14

### Added

- 面板 API `GET /panel/export` 改为真正的 CSV 文件导出：返回 `text/csv; charset=utf-8`，带 UTF-8 BOM（Excel 可直接打开），并通过 `Content-Disposition: attachment; filename="astr-relay-YYYY-MM-DD.csv"` 触发浏览器下载；仍为只读 GET，不改动任何配置或状态。
- CSV 列包含：记录类型、日期、配置文件 ID / 名称、Bot、模型名称、Provider ID、角色、是否在池中、是否当前接力、调用次数、输入未缓存 Token、输入缓存 Token、输出 Token、精确 Token 合计、估算 Token、失败次数、冷却剩余秒。覆盖五类记录：全局汇总、配置文件汇总、配置文件 × 模型、配置文件 × Bot × 模型、全局模型；所有配置文件（含今日零消耗）与全部 chat 模型都列出，精确 Token 与估算 Token 分列。
- 面板新增 3 秒开屏动画：logo、旋转光环、标题与 3 秒进度条；2.4 秒起淡出，3 秒移除遮罩。`prefers-reduced-motion` 下跳过动画直接显示面板。
- 新增插件图标 `logo.png`（512×512），面板开屏与标题栏显示 logo（内嵌数据，离线可用）。

### Changed

- 面板「导出 JSON」按钮改为「导出 CSV」，通过宿主插件页桥接的 `download()` 携带登录状态下载对账 CSV；直接访问接口也返回文件响应。
- README 与 metadata 描述同步补充 CSV 导出与开屏动画说明；修复说明中的导出入口位置描述。

## [1.1.0] - 2026-12-14

### Added

- 每个配置文件独立的模型池：自动读取该配置文件的主对话模型与回退对话模型的第一个，来回循环；主模型留空时取宿主默认，回退为空或相同时退化为单模型。兼容 AstrBot 4.30 的 agent 配置、4.29 的 agent_runner 配置以及旧版 provider_settings 键位。
- 四种轮换模式：tok（按 Token 消耗阈值）、次（按调用次数，默认每模型连续 25 次后切换）、时分（按分钟/小时，默认 360 分钟）、天（按天，默认 1 天）；配置项可切换，没有任何选模型的项。
- 面板新增「配置文件」分区：列出宿主所有配置文件，显示每个配置文件的主模型与回退第一个、当前接力的模型、轮换进度（剩余次数 / 剩余 Token / 距下次切换时间）、按模型的今日消耗、按 bot 的消耗分栏；零消耗的配置文件也列出。
- 账本新增配置文件维度：按「配置文件 × bot × 模型」记账；启动补账在 AstrBot 4.30+ 改读 chat_request_stats，旧版回落 provider_stats，只补启动前数据；旧版无配置文件维度的账归入「未记录配置文件（旧数据）」显示。
- README 底部新增「问题反馈与贡献」区，并补充关于主模型 / 回退第一个轮换规则的说明。

### Changed

- 轮换依据从“按当日 Token 用量赤字轮换全局所有 chat provider”改为“按配置文件 + 可选的 tok / 次 / 时分 / 天 模式”；默认按次，每 25 次换另一个模型。
- 配置新增 rotate_mode、rotate_count、rotate_tokens、rotate_minutes、rotate_days；原有 enable、day_reset_hour、quota_guard 保持默认不变。
- 按次/按 Token 模式在每日日切时计数清零并回到主模型；时分模式从日切时刻起重新计时；天模式按锚定日每 N 天切换一次。
- 面板整体数据改为按配置文件 + 全局双视图，保持只读取向、白/黑主题与入场动画。

### Fixed

- 修正 AstrBot 4.30.3 下启动补账原先读取已停止写入的 provider_stats 的问题，改为优先读取 chat_request_stats。
- 修正工具循环场景下按次口径：每次对话请求（OnLLMRequestEvent）计 1 次，同一次消息内的工具循环不重复计次，避免把一次回答算成多次切换。

## [0.1.0] - 2026-12-14

### Added

- 自动发现宿主已配置的 chat 类型 provider 建池，身份只认 provider_id：同名模型不会合并，语音、向量等非 chat 类型不入池。
- 按当日用量赤字轮换，等额时严格交替（A→B→A→B）；带图请求只挑声明了视觉能力的模型，上下文装不下的模型不参与本次竞争。
- 每 10 分钟例行巡检：同步 provider 增删、直接采用宿主当前顺序；选后做存在性校验，失效时当场重新同步再选，仍失效则交回宿主默认模型，不写入非法 id。
- 限流或余额不足立即冷却并临时降权；普通错误连续 3 次后指数退避冷却，到期自动回池（由 quota_guard 开关控制）。
- 按对话模型唯一主维度记账：请求数、输入未缓存 / 缓存 token、输出 token、失败数；按 bot 账号分栏；估算 token 单列；启动时只读宿主 provider_stats 补账，仅补启动前数据不重复计数。
- 文件职责分离：state.json（池基线、模型增减计数与相对上次巡检的消耗增量）、ledger/YYYY-MM-DD.json（日账，保留 30 天）、changes.jsonl（入池 / 出池 / 顺序变化流水，移除模型时冻结其当日消耗）。
- 只读面板：白 / 黑玻璃主题，一次性入场动画不超过 600ms 且支持 prefers-reduced-motion；展示今日用量、目标 / 实际占比、今日增减、事件流与只读 JSON 导出，没有选模型或改池子的入口。
- 配置项仅三项：enable（默认 true）、day_reset_hour（默认 0）、quota_guard（默认 true），均与选模型无关。
