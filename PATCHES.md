# 相对原始扫描器的变更

策略逻辑未改变。代码中不存在真实下单逻辑，也未添加。

1. `public_signals.py`（新文件）和 `settings.json`（新文件）：活动模型列表、过滤（BTC 4H 状态、最小止损）、
   仓位大小、日亏损限额和信号数量限额、Telegram 消息格式。
2. `scanner.py`：
   - 引入 `public_signals`，常量 `PUBLIC_ACTIVE`；
   - 主纸面日志只登记 `PUBLIC_ACTIVE` 中的模型；
   - top_trader 和 trap 日志只为 `PUBLIC_ACTIVE` 中的模型写入；
   - `contracts` 变量提前初始化（BingX 最小下单量需要）；
   - 不再调用 `prepare_profit_signals(...)`、不再向 Telegram 前置 `vwap_quote.alerts(...)`，只发送 `public_signals.prepare(...)` 的结果；
   - `latest.json` 新增字段 `public_signals`。
3. `strategy_lab.py`：`update()` 只登记活动模型列表中的候选。
4. `profit_review_watchlist.json`：初始空注册表 `{"variants": {}}`（原版由上次运行创建；没有它扫描器在空状态下会崩溃）。
5. `tests/test_scanner.py`：两个关于 `claude_flag.py` 的测试标记为 `skip`（项目中没有该模块）。新增 `tests/test_public_signals.py`。
6. `.github/workflows/skan.yml`（新文件）：只运行 `python scanner.py`，状态保存在 `state` 分支。


## 新增：多单(LONG) 模型
- `settings.json`：`active_models` 中加入 `BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H`（别名由 `scanner.py` 中的 `bull_long_regime.promote_all` 创建 — 代码未改，已用 6 条真实信号复现验证）；`block_btc_4h_regimes` 拆分为 `_short`（TRANSITION/UNKNOWN）和 `_long`（TRANSITION/UNKNOWN/DOWNTREND）。
- `public_signals.py`：BTC 状态过滤按信号方向选择；跳过原因 `BTC_4H_<状态>_<LONG|SHORT>`。
- `tests/test_public_signals.py`：多单(LONG) 的状态与最小止损测试。

## 新增：自适应权重
- `public_signals.py`：登记已发送（`state.public_signals.sent`）和暂停模型的「虚拟」信号（`virtual`）的结果，每天 UTC 重算一次权重（`weights`），按权重顺序发送，每周摘要。参数 — `settings.json → weighting`。
- `tests/test_public_signals.py`：滚动统计、权重、暂停/恢复、发送顺序、日限额和摘要的测试。

## 半自动（半 live）模式
- 交易信号：标题「🟢/🔴 交易信号」，杠杆 ≤ 5×（仓位裁到 本金×5，实际风险低于计划的 50% 时跳过），风险 ≤ 2%（权重 2% / 1.5% / 1%），日止损 −4%，每天最多 4 个信号。下单代码依旧不存在。

## 新增：低优先级 live 模型和 paper-only 多单(LONG)
- `settings.json`：`ROLLING_VWAP_REV_SHORT_15M`、`WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER` 加入 `active_models`，风险 1%（`low_priority_models`）；`paper_only_models`（`VP_SUPPORT_LONG_1H`、`OVERSOLD_HL_BREAK_LONG_1H`）；转正规则（`promote_min_trades`/`promote_min_pf`）。
- `new_longs.py`（新）：两个 paper-only 多单(LONG) 的计算；`scanner.py` 把它们的候选加入日志；`paper_journal.py`：新名称的持仓期限和重复正则。
- `public_signals.py`：paper-only 模型在 `state.public_signals.paper` 中跟踪（BTC 4H 状态、冲击、ATR 只记录、不拦截），不占用名额/预算。

## 新增：评级、BTC 冲击、ATR、按时间出场、统计
- `public_signals.py`：`grade_signal`（A/B/C；C 以及 `only_a_signals` 下的 B — 只进纸面日志）、`btc_shock`、`atr_pct`/`atr_flag`、`time_exit_bars`/`apply_time_exit`、名额顺序「原始模型 → 评级 → 权重」。
- `public_stats.py`（新）：每日文件 `stats/daily/*.json`、`stats/summary.json`、日报文本。
- `paper_journal.py`：常量 `TIME_EXIT_REASON`（默认 `'timeout'`）；`scanner.py` 设置 `'time_exit'` 并用 `settings.json → time_exit` 的值替换公开版模型的 `HOLDS`（包括 `MTF_LAB_WEEKLY_FLIP_SHORT_1H`：72 → 24 根K线）。
- `.github/workflows/skan.yml`：`stats/` 目录也保存到 `state` 分支。
- 测试：`tests/test_public_extras.py`、`tests/test_new_longs.py`。

## 新增：CVD 代理（paper-only）
- `cvd_flow.py`（新）：Binance taker-buy K线（合约 → 现货镜像）、CVD 指标、信号标注、paper 模型 `CVD_DIVERGENCE_REV_1H`；带缓存、请求限额和回退的提供者。
- `scanner.py`：创建提供者，为前 12 个币种计算模型；`paper_journal.py`：`CVD_` 的持仓期限和重复正则。
- `public_signals.py`：`sent`/`virtual`/`paper` 中的 `cvd_*` 标注（不拦截 live）、`settings.json → cvd`，模型加入 `paper_only_models`。
- `settings.json` 与代码保持一致（5 个 live 模型、paper-only、全部设置块）。
- 测试：`tests/test_cvd_flow.py`；`tests/test_weak_short_paper.py` — 持仓期限检查放宽（由 time_exit 替换）。

## 风险变更（t28u）
- `risk_pct` 2%（原 1%），权重 ⭐ 2% / 加号 1.5% / 减号 1%；10 笔以内：原始空单(SHORT) 2%，多单(LONG) 1.5%；`ROLLING_VWAP_REV_SHORT_15M` 和 `WEAK_BREAKDOWN…` — 1%；日限额 −4%（原 −3%；自 t34u 起 −6.7%，风控保护 −2%/−3%）。每天 4 个信号和杠杆 ≤ 5× 不变。测试已更新（+`RiskScaleTests`）。

## 风险起步期（t30u）
- `public_signals.py`：`ramp_stage`（持久化的已平仓 live 信号计数器 `state.public_signals.ramp`）、`apply_ramp`（风险与权重 × `risk_ramp.factor`）、`stage_line`；阶段显示在信号、周报和 `public_signals_latest.json → risk_stage` 中。设置 `settings.json → risk_ramp`（`trades_threshold`=10、`factor`=0.5、`force_stage`、`offset`、`enabled`）。测试：`RampTests`。

## BingX 只读账户（t31u）
- `bingx_account.py`（新）：白名单守卫（仅 GET、4 个路径）、无重定向的签名客户端、内存中的账户快照；`public_signals.py`：权益用于仓位计算、起步期使用真实已平仓交易、当日 PnL、跳过已持仓币种、不可用时每天一条通知；`scanner.py`：`prepare` 前取快照，日志只写状态；`skan.yml`：从 secrets 注入 env `BINGX_API_KEY`/`BINGX_SECRET_KEY`。账户数据不在任何地方保存。测试：`tests/test_bingx_account.py`。

## Paper-only：动量组合、funding、OI（t32u）
- 新文件：`deriv_data.py`（funding/行情/OI 序列）、`deriv_models.py`（BREAKOUT_OI_VOL_4H、OI_PRICE_EXPANSION_REAL_OI_SHORT/LONG_1H）、`momentum_ls.py`（MOMENTUM_LS_PORTFOLIO）、`tests/test_deriv_t32.py`。
- `public_signals.py`：`funding_note`/`note`（每条 sent/virtual/paper 的 funding_pct8h、funding_pass）、`funding_filter.enforce_live`（默认 false）、设置 `deriv`、`momentum_ls`、三个新 paper-only 模型、周报行；`public_stats.py`：`by_funding_pass`、`funding_all`。
- `scanner.py`：每次运行一次 funding + 行情请求，12 个币的 OI 快照，组合更新，基于这 12 个币的 OI/突破候选。错误不会导致扫描崩溃。
- `paper_journal.py`：HOLDS 和前缀 `BREAKOUT_`。

## 按日风控保护和日报（t33u）
- `public_signals.py`：设置 `protection`、`daily_report_telegram=true`、`report_every_days`；REDUCE/STOP 层级（`PROTECTION_STOP`、通知 `PUBLIC_PROTECT_STOP:`）、信号中的「风控保护」行、`report_days_due`、`daily_report_text`、累计 `ps['cum']`（R 和纸面评分 $）。
- `bingx_account.py`：`snapshot(..., report_days)` 额外计算本期及自起始日期的 PnL（仅 GET /user/income，且只在本轮发送报告时调用）；`max_calls` 40。
- 测试：`tests/test_protection_report.py`。

## 其他（t35u–t37u）
- `only_a_signals` 默认 true；动量宇宙 — 所有超过 $300k 的永续，线程池 + `pending` 缓存；日报头部（状态/最大风险/阶段/仅 A/live 模型数），每次风控保护切换都推送通知（`PUBLIC_PROTECT_REDUCE/STOP`）。
- 临时覆盖 `protection.disabled_until`（2026-12-11T00:00Z 之前关闭所有按日亏的止损，之后自动恢复）。
- BingX 组合：`portfolio.py`，扩展 `bingx_account.snapshot`（positions/trades），报告中的「组合」部分，平仓通知（`PRIVATE:PFCLOSE:`），`tests/test_portfolio.py`。


## t38u–t42u
- 新文件：`cvd_trades.py`（短周期流：1m taker-buy K线 → aggTrades → BingX 成交）、`filters4h.py`（EMA50/200、RSI14、Supertrend）、`liquidations.py`（OKX/OI 提醒 + LIQ_* 候选）、`news_impulse.py`（NEWS_IMPULSE_15M）。
- `cvd_flow.py`：`annotate_scales`（cvd4h/24h/1h）、`Provider.flow`；`public_signals.py`：`flags_note`/`note(row, s, market)`、`flags_line`、`majors_state`、`time_exit_alerts`、`rank_models`、`whatif_lines`、`loss_reasons`/`review_notes`/`failure_counts`、`leverage_max`/`pick_leverage`/`mmr_for`、`sizing_line`/`leverage_line`；`public_stats.whatif`。
- `scanner.py`：news_impulse 钩子（在币种循环中）、强平（循环前请求，循环后处理候选）、CVD 和强平数据源打印；`paper_journal.py`：新 paper 模型的 HOLDS=8、前缀 NEWS_/LIQ_。
- 设置：`majors_only`、`ranking`、`liquidations`、`news_impulse`、`review`、`leverage`、`filters4h`、`time_exit_alert`、`cvd.*`（short_flow…）。

## t43u–t44u
- `exit_sim.py`（新）：按日志 K线模拟 plain / partial_be / pyramiding 出场模式；`adds_plan`（总风险不变量）。
- `public_signals.py`：`exit_mode`、`partial_be`、`pyramiding`、`streak_boost`；`account_modes`（已平仓信号的核算 R）、`exit_plan_lines`、`pyramid_plan`、`exit_alerts`、`exit_modes_summary`、`win_streak`/`streak_info`/`boosted_risk`。
- `sent`/`virtual` 记录的核算 `r` 现在按 `exit_mode`（partial_be）计算：影响自适应权重、当日/风控保护核算；原始 R 保存在 `r_plain`。
- 测试：`tests/test_t43_t44.py`。

## t46u
- `account_report.py`（新）：Telegram 账户摘要；`bingx_account.snapshot` 在内存中保留 `balance_raw`/`positions_raw`。
- `.github/workflows/skan.yml`：入口 `account_report`；设置时跳过 scan/save-state 步骤。
- `public_signals.py`：`promotion_candidates`、`promotion_lines`，设置 `promotion`。测试：`tests/test_t46.py`。

## PUMP_FADE_SHORT_15M_1H
- `pump_fade.py`（新）：2–8 小时 ≥15% 的拉升、15m/1h 弱势扳机、按行情扫描宽广宇宙；`scanner.py` — 钩子；`paper_journal.py` — 保存标注；`public_signals.py` — `pump_tags`、模型的出场模式。测试：`tests/test_pump_fade.py`。

## VWAP_RANGE_REV_1H
- 新模块 `vwap_range.py`（12 根 1h K线的 VWAP/σ、72 根K线的 ER、多单/空单信号），在 `scanner.py` 中于 PUMP_FADE 之后接入。
- `paper_only_models` + `VWAP_RANGE_REV_1H`；持仓 48 根 1h K线（`time_exit.bars_by_model`）；「每币一个仓位」检查中的前缀 `VWAP_RANGE_`。
- 若候选带有 `fixed_take`，`with_full_stop_policy` 不重写止盈（目标 = 入场时 VWAP）。
- 标注 `stop_below_live_min`、`would_block_regime`、`would_block_shock` 保存在日志和纸面账簿中。
- `.github/workflows/skan.yml` 中的 GitHub 内置调度未恢复（用户已在 bfdec24 删除）；测试 `test_t46` 现在校验 `schedule:` 不存在。

## 空单(SHORT) 在 BTC 4H TRANSITION 时放行（2026-12-11）
- `block_btc_4h_regimes_short`：`['TRANSITION', 'UNKNOWN']` → `['UNKNOWN']`（`settings.json` 和 public_signals.py 的 `DEFAULTS` 中）。多单(LONG) 未变：仍在 TRANSITION / UNKNOWN / DOWNTREND 被拦截。风险大小和冲击过滤未变。
- 纸面模型（VWAP_RANGE_REV_1H、PUMP_FADE_SHORT_15M_1H）的 `would_block_regime` 标注使用同一设置，因此空单(SHORT) 在 TRANSITION 下现在为 false。已记录的标注不重算。

## state 分支不再覆盖 main 的代码和设置（T-8）
- 原因：Restore 步骤执行 `git checkout FETCH_HEAD -- .`，把 state 分支中所有文件（包括代码、`settings.json` 和 workflow）都恢复了回来。state 分支中含有它们的旧副本，因为 Save 步骤无法清理索引（不带 `-f` 的 `git rm -r --cached .` 因「staged content different…」失败），于是代码/设置混进了 state。
- 修复：Restore 只恢复状态文件（根目录的 json/txt 和 `stats/`，排除 `settings.json`、`requirements.txt`、`cmc_rank_snapshot.json`）。Save 用 `-f` 清理索引，因此 state 只包含状态文件。state 分支的 force-push 保留。GitHub 内置调度未恢复。

## 规则审计、PUMP_FADE 2/3、BingX 100410 重试、TRANSITION 中的 B-空单(SHORT)（2026-12-11）
- 审计：最近一次运行（#27）的生效设置与 main 及预期清单一致（5 个 live 模型、起步期 1%/权重 ×0.5、连胜 ×1.5 ≤2.5%、杠杆 A≤10×/B,C≤5×、风控保护 −2/−3/−6.7% 且覆盖至 2026-12-11T00:00Z、每天 4 个信号、only-A、partial_be、按时间出场 48/24/12、BTC 状态、冲击 1.5%/3%、最小止损 2%、ATR、强平 ≤2/天、paper 模型）。未发现过时值。`notified` 中的键 `PUBLIC_HALT:2026-12-10` 是 10 日更早一次运行（约 18:12 北京时间 = UTC+7 22:12）写入的，当日亏损曾 ≤ −6.7%；在 `halted=false` 且风控保护被覆盖的情况下它不影响任何行为。
- `pump_fade`：弱势扳机 — 3 个特征中的 2 个（`min_signs`），成交量 < 75%（`vol_decline_ratio`），`trigger_signs` 写入日志。
- `http_retry.py` + `scanner.http_json`：BingX GET 在 100410 时重试（1/2/4 秒 + 抖动，休眠预算 120 秒），日志行 `bingx_retry:`。
- `b_short_transition`：TRANSITION 中 B SHORT 的 live 例外（风险 ≤1%、杠杆 ≤5×、Telegram 中标记）；见 README。
- 测试：tests/test_http_retry.py、tests/test_b_short_transition.py，更新 tests/test_pump_fade.py。

## ROLLING_VWAP / WEAK_BREAKDOWN：起步期内 1%（2026-12-11）
- `risk_ramp.exempt_low_priority_models` — 两个低优先级 live 模型的起步期豁免；连胜加成后的风险按各自上限限制。已保存的被削减权重会提升到当前默认值。
- 测试：tests/test_low_priority_ramp_exempt.py；更新 tests/test_public_extras.py 中的预期（0.5 → 1.0）。

## 手动交易、手续费、持仓监控（2026-12-11）
- `result_series`：账户的手动已平仓交易（按 PnL 符号）参与连胜；统计自 `count_trades_since` 起的交易；账户历史可用时不再用信号代替。`ramp_stage`：不透明的 `ramp.acct_count` 作为备用。
- `fees`（taker 0.05% + 每边滑点 0.05%）进入 `size_position`；消息中显示「含费风险」。
- `position_watch.py`：未平仓持仓提醒（无止损、杠杆 >10×、+1R、接近强平）；`bingx_account`：白名单 + `/trade/openOrders`（GET），扩展的 `parse_positions_detail`；scanner 中加 `position_watch:` 行（不含账户数据）。
- 测试：tests/test_account_features.py（34 个）；预期从「风险 $…」改为「含费风险 $…」。

## paper 模型的「转正提醒」（2026-12-11）
- `promotion_alert.py` + 在 `prepare` 中调用；设置 `promotion_alert`；测试 `tests/test_promotion_alert.py`。

## 2026-12-11（UTC）临时关闭当日风控保护
- `protection.disabled_until` 从 2026-12-11T00:00:00Z 延长至 2026-12-12T00:00:00Z（UTC+7 12.12 07:00）：在此之前按日亏的止损（−2%/−3%/−6.7%）不生效，之后风控保护自动开启。风险限额、杠杆、每天 4 个信号和 only-A 未变。

## 本金增长（2026-12-11）
- `public_signals`：`equity_tier`、`early_full_risk`、`limit_entry`、硬上限 3%、阶段行中的风险档；`size_position(_maker_entry_pct)`；`trailing_runner` 核算（状态 `runner`、`r_trail`）。
- `exit_sim`：`atr_series`、`trail_stop`、`simulate_trail`。`bingx_account`：`peak_from_income`（峰值仅在内存）。`position_watch`：`be_stop`、`pyramid_add/pyramid_hint`、`trail_hint`、公开 K线。
- 设置：`equity_tiers`、`early_full_risk`、`trailing_runner`、`limit_entry`、`position_watch.pyramid_hint/trail_hint`。测试：`tests/test_growth_upgrades.py`。

## RS_LONG_VS_BTC_DOWN_1H（2026-12-11）
- 新 paper 模型：`rs_long_vs_btc.py`、`rs_long_backtest.py`，设置 `rs_long`、`paper_only_models`、`paper_journal.HOLDS`（24 根K线）和按币种防重复、标注 `rs_*` 和 `would_block_*`（`rs_tags`）、`scanner.py` 中的钩子。runner 币种固定在扫描范围内。测试：`tests/test_rs_long.py`。

## live 信号的新风险方案（2026-12-11）
- `public_signals.risk_stage_choice`，设置 `risk_stages`；`bingx_account.snapshot` 计算 `net_pnl_since`（仅在内存）；缩放的当日风控保护。测试：`tests/test_risk_stages.py`；旧的 risk 测试改为 `risk_stages.enabled=false`。

## PUMP_FADE_SHORT_15M_1H → live，低优先级（2026-12-12）
- `active_models` + PUMP_FADE，`paper_only_models` − PUMP_FADE，`low_priority_models` 1.0，`exempt_low_priority_models`；新设置 `low_priority_max_leverage` = 5（低优先级模型杠杆 ≤ 5×）。测试：`tests/test_pump_fade_live.py`；更新旧测试的预期。

## workflow 超时：12 → 20 分钟（2026-12-12）
运行 #130–#132 恰好在 job 启动约 12 分 8 秒后被中断（「cancelled」）— 这是 `scan` job 的 `timeout-minutes: 12` 限额，而不是被下一次运行取消。第一次中断（#130）发生在 df4d2a1，即 PUMP_FADE 转 live 之前，所以与 PUMP_FADE 变更无关。主要时间花在以每请求 1.05 秒节流下载 K线（约 560 帧约 10 分钟），加上 BingX 100410 重试（68–97 秒休眠）和每小时一次的 rs_long（约 31 秒）— 扫描总时长略超 12 分钟。限额提高到 20 分钟；币对列表未变，`schedule:` 未添加，e5e6ad1 的 state 逻辑未动。

## PUMP_FADE_SHORT_15M_1H 免于自适应权重暂停（2026-12-12）
- 新列表 `weighting.adaptive_pause_exempt_models` = ["PUMP_FADE_SHORT_15M_1H"]。列表中的模型不会因滚动 PF 被暂停（风险 0），即使之前已暂停；已保存的暂停立即解除，无需等待每日重算。
- PUMP_FADE 的风险保持 ≤ 1%（低优先级），杠杆 ≤ 5×。其他模型（包括 ROLLING_VWAP）照旧暂停。测试：`tests/test_pump_fade_pause_exempt.py`。

## ROLLING_VWAP_REV_SHORT_15M：低优先级权重 1.0 → 0.5（2026-12-12）
- `low_priority_models.ROLLING_VWAP_REV_SHORT_15M` = 0.5 → 信号风险 0.5%（包括阶段 1/2、连胜加成和「TRANSITION 中 B-空单(SHORT)」例外）；Telegram 中显示「权重 0.5% 风险」。没有会提升 0.5% 的风险下限。其他模型未变。
- 更新旧测试预期；新测试：`tests/test_rolling_vwap_half_risk.py`。

## 当日风控保护不受手动交易影响（2026-12-13）
- `protection.signal_only.enabled` = true。当日风控保护（×0.5 / 止损 / 日限额）只统计与 `sent` 中已发送信号匹配的账户已平仓交易的已实现 PnL：同币种同方向，开仓在窗口 [信号发送 − 5 分钟; 发送 + 窗口] 内。窗口 = `limit_entry.valid_bars`（2）× 信号时间框架 + 1 × 时间框架，但不小于 60 分钟、不大于 12 小时（15m → 60 分钟，1h → 3 小时，4h → 12 小时）。每笔交易和信号只计一次。未实现 PnL 和账户其余交易不计。
- 若没有账户交易历史，则使用扫描器自己对已发送信号的核算（`realized_today`）。
- 风险阶段：进入阶段 2 的净结果和回撤 ≥15% 的降级按同样的信号交易计算（无历史 — 按扫描器核算）。权益阶梯（已关闭）的回撤降级也只按信号。
- 风控保护每次运行都重算，因此今天已开启的风控保护如果信号结果回到阈值之上，会在下次运行解除。
- 风控保护消息：「扫描器信号交易在 UTC 当日的结结果 …」。杠杆提醒未变。state/日志中不写账户金额。
- 测试：`tests/test_signal_only_protection.py`；更新旧测试预期。
- 暂停（STOP、protect_stop）和日亏损限额使用与 ×0.5 相同的 `day_pct`，所以也只按信号交易计算。状态不保存当前暂停：tier/halted 每次运行重算，notified 中的 `PUBLIC_PROTECT_*` 标记只用于避免重复推送。

## RESEARCH_PAPERS：研究机器人的三个纸面模型（2026-12-13）
- 新增 `research_papers.py` + `settings.json`/`DEFAULTS` 中的 `research_papers` 块（在 `NESTED` 中），在 `scanner.py` 的 `rs_long` 之后调用（**不**加入 `probe_candidates`，不碰 Telegram）。模型：VWAP_RANGE_MR_SENS_1H_PAPER、MT_M1TREND_D1DIP_1D_PAPER、C9S2_RETAIL_VS_TREND_1H_PAPER。自有状态文件：`research_paper_log.json`、`research_bars_1h.json`、`research_lsr_cache.json`、`research_paper_latest.json`（由现有的 `state` 分支保存机制顺带保存；workflow 未改，`schedule:` 未添加）。
- `live` 模型、评级、风险、风控保护、`paper_only_models`、`low_priority_models`、`VWAP_RANGE_REV_1H` — 均未改动。
- 仅公开 GET（BingX K线、Binance `/futures/data/globalLongShortAccountRatio`）；无订单、无机密、无账户数据。
- 现行 VWAP_RANGE_REV_1H 与 vwap_range_mr_sens 规格的差异（模型未改动）：(1) 通道 = VWAP12 ± 1 个局部 σ（同样 12 根K线典型价的成交量加权标准差），而不是 1 个日 σ（30 天 1h 收益率 std ×√24）→ 入场频繁得多且更贴近 VWAP（到止盈距离的中位数 ≈1.4%，而山寨币的 1σ_日 通常为 3–6%），成本吃掉 R 的显著部分（每轮 ≈0.09R）；(2) 宇宙 — 所有成交额 ≥ $300k 的 BingX USDT 永续（约 190 个币），而不是 11 个币；(3) 入场按**下一根**K线开盘（日志 OBSERVED_NEXT_FUTURE_OPEN），而不是按信号收盘；(4) 日志成本每边 0.05% 手续费 + 0.05% 滑点（每轮 0.2%），而研究为 0.14%（A）；(5) 止损过滤 0.05–25% 和标注 stop_below_live_min（规格中没有）；(6) 日志结果在 K线内按 high/low 计算（有歧义时止损优先），而研究只按收盘出场；最长 48 根K线一致；(7) ER 用 |Δclose|（算术）而非对数收益率 — 差异可忽略；(8) VWAP 权重用 BingX 基础成交量，研究用 Binance 报价成交量。其余一致：VWAP12 按 (H+L+C)/3、ER72<0.1、双向、TP = 入场时 VWAP、SL = 距离的 1.5 倍、最长 48 小时。
- 2026-12-14：VWAP_RANGE_REV_1H → live，低优先级，风险 0.5%，杠杆 ≤ 5×（与 ROLLING_VWAP_REV_SHORT_15M 相同）。


## 只扫描 Binance 可下单的币种（2026-12-15）
- 新增 `binance_perp_filter.py`：解析 Binance `/fapi/v1/exchangeInfo`（PERPETUAL + USDT + TRADING），并提供 1000X 变体映射（`SHIB` ↔ `1000SHIB`）。仅用于「可下单性」过滤，行情数据源仍是 BingX。
- `scanner.py`：在宇宙选择（`select_bingx_universe`）之后对 `scan_symbols` 做交集过滤；pinned（有未平仓纸面仓位）不过滤；`universe_info.binance_symbols_only` 记录白名单数量、缓存状态、被排除币种。
- 白名单缓存在 `state.binance_perp`（每天最多刷新一次）；Binance 不可达（如 GitHub runner 被 HTTP 451）时沿用缓存，仍不可用则使用仓库快照 `binance_perp_whitelist.json` 兜底（state 同步已排除该文件），从未成功获取过则 fail-open（不过滤），并记录 `BINANCE_WHITELIST_UNAVAILABLE_FAIL_OPEN`。刷新快照：`python binance_perp_filter.py refresh`。
- 配置：`settings.json → binance_symbols_only: true`（默认开）；环境变量 `BINANCE_SYMBOLS_ONLY=0` 可关闭。测试：`tests/test_binance_perp_filter.py`。
