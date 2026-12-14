# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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
