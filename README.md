# crypto-signal-scanner

BingX USDT 合约的公开「纯净版」信号扫描器（时间框架 15m/30m/1h/4h）。
它**在 GitHub Actions 上免费运行**，并把信号发到 Telegram。

> ⚠️ **半自动（半 live）模式。** Telegram 里的信号是可交易信号（可以手动跟单），但扫描器本身只读取
> BingX 公开市场数据，不使用交易所 API 密钥、看不到账户，也**不会下单**——
> 决策与执行永远由你负责。策略的历史盈利性并未被证明；只用你愿意冒险的资金交易
> （每笔交易的风险在最初 10 笔已平仓信号里限制为本金的 1%，之后为 2%，但这并不保证不亏损）。内部结果跟踪均为纸面模拟。

仓库地址：<https://github.com/prokreker565-maker/crypto-signal-scanner>

## 这个版本做什么

模型列表（见 `settings.json` 的 `active_models` / `paper_only_models`，其余模型已停用，代码未删除）：

**Live（信号发到 Telegram），按日内名额的优先顺序：**
- `OI_PRICE_EXPANSION_PROXY_SHORT_1H` — 价格波动且持仓量（OI）上升时做空 1H（12 个主流币）；
- `MTF_LAB_WEEKLY_FLIP_SHORT_1H` — 依据「周线趋势翻转」做空 1H；
- `BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H` — **多单(LONG)** 1H：「扫止损并反转」，仅在 BTC 4H 为多头时生成（`bull_long_regime.py`）；
- `ROLLING_VWAP_REV_SHORT_15M` 和 `WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER` — 低优先级的空单(SHORT)：**风险不超过 1%**（包括 10 笔交易之后——自适应权重给它们的额度也不超过 1%），每日名额不超过 `low_priority_max_per_day` = 2 个；原始三个模型总是优先占用名额。其余规则（BTC 4H 过滤、止损 ≥ 2%、无重复、自动暂停）相同。

**仅纸面（Paper-only，只做纸面跟踪，不会作为交易信号发到 Telegram，不占用每天 4 个名额和 −4% 预算）：**
- `VP_SUPPORT_LONG_1H` — 依据过去一天和过去一周的 1h-K线计算成交量分布（K线成交量按其 high–low 区间分布到 48 个价格格子；POC、70% 价值区、VAL）。信号：K线从上方触及（`low` ≤ 价位 × 1.001）POC 或 VAL，收在该价位之上，成交量 ≥ 20 根均量的 1.3 倍。止损 = 价位 − 0.15 ATR（若止损距离小于 2% 则跳过），止盈 RR 2。
- `OVERSOLD_HL_BREAK_LONG_1H` — 最近 36 根K线内出现超卖（RSI14 < 30 或收盘 ≤ 滚动 VWAP（48 小时）− 2 ATR），随后形成更高的低点（swing low 高于超卖低点），之后 1h-K线**收盘突破**两者之间的最新 swing high（不晚于 higher low 之后 12 根K线）。止损失于 higher low 下方，止盈 RR 2，止损 ≥ 2%。
- 对纸面模型来说，BTC 4H 状态、BTC 冲击与 ATR **只记录、不拦截**（以积累统计）；根据记录的字段，之后可以计算「假如有过滤」的结果（`stats/summary.json → paper_only → <模型> → by_regime / by_btc_shock / by_atr_flag`）。
- **升级为 live 需要手动操作：** 当某纸面模型已平仓 ≥ `promote_min_trades` = 15 笔且 PF > 1.0（周报会标注「已具备升级条件」）时，把它从 `paper_only_models` 移到 `active_models`，并在 `settings.json` 的 `low_priority_models` 中把风险设为 0.5%。没有自动升级。

Telegram 里**只收到 live 模型的信号**（外加第一次启动时一条「连接测试」消息——可用变量 `SIGNAL_SKIP_TELEGRAM_CONNECTION_TEST=1` 关闭；外加日限额触发时的一条通知和每周一的简短周报）。没有任何摘要、「观察」或研究类消息。对每个信号：

1. **BTC 4H 过滤**（`market_regime_v4`/`market_regime_gate`）：空单(SHORT) 仅在 `UNKNOWN` 状态放行（自 2026-12-11 起 `TRANSITION` 对空单(SHORT) 也放行）；多单(LONG) — 在 `TRANSITION`、`UNKNOWN` 或 `DOWNTREND`（`settings.json` 中的 `block_btc_4h_regimes_short` / `block_btc_4h_regimes_long`）。
   ⚠️ 多单(LONG)模型依据更宽松的多头过滤触发（BTC 4H EMA20 上升），而 `market_regime_v4` 更严格：日志显示 31 个多单(LONG)信号中有 30 个出现在 `TRANSITION`，因此在当前设置下，多单(LONG)会很少出现，甚至完全不出，直到 BTC 进入 `UPTREND`/`RANGE`。
1a. **BTC 冲击**（`btc_shock`）：若 BTC 最近一根已收盘 1h K线 ≤ −1.5% 或 4 小时内 ≤ −3%，则拦截山寨币多单(LONG)（`BTC_SHOCK_DOWN_LONG`）；若 ≥ +1.5% / ≥ +3%，则拦截空单(SHORT)（`BTC_SHOCK_UP_SHORT`）。阈值 `h1_pct`、`h4_pct`，开关 `enabled`。
1b. **ATR 波动率过滤**（`atr_filter.bounds_pct`）：模型时间框架上的 ATR14 占价格百分比；低于下限（`ATR_BELOW_MIN`）或高于上限（`ATR_ABOVE_MAX`）时跳过入场。默认 15m：0.25–2.5%，1h：0.5–5%，4h：1–10%。这些是初始值，**未在纸面数据上调优**（数据尚少）——可参考纸面模型的 `stats/summary.json → by_atr_flag` 自行微调。
2. **止损过滤：** 若止损距信号价格小于 2% 则跳过（否则手续费和滑点会吃掉结果）。
3. **仓位大小**（本金 `deposit_usd` = $80，每笔交易风险 = 模型权重，**「起步期」阶段最多 1%（$0.80），完整阶段为 `risk_pct` = 2%（$1.60）**；见「自适应权重」）：数量 = 风险$ / (止损% + 0.2% 成本)。**杠杆取决于评级**（`leverage.max_by_grade`：**A — 最高 10×，B/C — 最高 5×**；风险 %、起步期、日限额和风控保护不变），模式为逐仓保证金。实际使用的杠杆 = `leverage.steps`（10→8→6→5→4…）中不超过评级上限、且**近似强平价**（入场 ∓ (1/杠杆 − 维持保证金率)；`maint_margin_rate` 0.5%，可按币种设置 `mmr_by_symbol`；BingX 无公开维护保证金率数据，故备用值 0.5%）位于**止损 + `liq_buffer_pct` 1.5% 缓冲之外**的最大档；否则降低杠杆。若按计算结果所需仓位超过 `余额 × 所选杠杆`，则**限制**到该上限，并在信号中显示更小的实际风险（⚠️）；若因限制导致实际风险低于计划的 50%，则**跳过**该信号（`NEEDS_OVER_MAX_LEVERAGE`）。若数量低于 BingX 最小下单量也会跳过（最小值取自合约数据；无数据时消息里标注「未校验」）。
4. **日限额（UTC 自然日，00:00 UTC 重置 = 北京时间 08:00）：**（a）若已发送信号当天实现结果达到 **−6.7% 本金**（备用硬上限；更早在 −3% 时风控保护已先触发，见下文）（按每个信号的实际风险计算，结果取自纸面跟踪），则当天不再发送新信号，并推送一条通知；（b）**每天最多 4 个信号发到 Telegram**（`max_signals_per_day`，变量 `MAX_SIGNALS_PER_DAY=4`）——达到时推送一条简短通知。以先触发的限额为准；若候选多于空位，权重更高的模型优先。
5. **无重复：** 同一币种、同一模型的已发送纸面信号未平仓前，不会出现新信号（`DUPLICATE_OPEN_TRADE_SAME_SYMBOL_MODEL`）。
6. 所有跳过原因都会写入 `public_signals_latest.json`（`state` 分支）、运行日志（`PUBLIC SKIP ...`）和 `state.json`。

### 风险起步期（最初 10 笔已平仓信号）

在发到 Telegram 的 live 信号**已平仓**数量少于 `risk_ramp.trades_threshold` = 10 时，处于**「起步期」**阶段：最大风险 1%（$0.80），所有权重 ×0.5 — ⭐最佳模型 1%，其余 avg R > 0 的 — 0.75%，avg R ≤ 0 的 — 0.5%；默认情况下 10 笔以内：原始空单(SHORT) 1%，多单(LONG) 0.75%，`ROLLING_VWAP_REV_SHORT_15M` 和 `WEAK_BREAKDOWN…` 0.5%。10 笔已平仓之后进入**「完整风险」**阶段：最大 2%（$1.60），权重 2% / 1.5% / 1%，额外空单(SHORT) 1%。硬性日亏损限额 −6.7%（风控保护更早，在 −2%/−3% 触发）和每天 4 个信号在两个阶段都相同。计数器保存在 `state.json`（`public_signals.ramp`），清理日志时不会丢失。阶段和计数在每条信号（「阶段: 起步期 3/10, 风险上限 1%」）和每周周报中显示；阶段切换会在最近一次运行时重新计算权重。
手动调整（如果你漏过一些信号，并认为统计口径应当不同）：`settings.json → risk_ramp`：`force_stage`（`null` — 自动，`"ramp"` 或 `"full"`）、`offset`（整数，加到已平仓计数上）、`enabled: false` — 立即完整风险、`factor`（0.5）、`trades_threshold`（10）。

### 模型自适应权重（风险取决于最新纸面结果）

每条已发送信号都会进入纸面日志跟踪（按模型自身的持仓规则：入场、止损、止盈、超时），并保存在 `state.json`（`state` 分支）。处于暂停状态的模型信号也会被跟踪（但不发到 Telegram）——以便模型能够恢复。

每天一次（00:00 UTC 后的首次运行）为每个模型计算**最近 20 笔已平仓纸面交易**的指标（不足 20 笔则取最近 14 天）：n、累计 R、平均 R、PF、WR。据此设置每笔交易风险（永远不超过 `risk_pct` = 1%）：

| 模型状态 | 风险 | 标记 |
|---|---|---|
| 已平仓交易少于 10 笔 | 默认：两个原始空单(SHORT) 2%，多单(LONG) 1.5%（VWAP-空单(SHORT) 和 WEAK_BREAKDOWN — 1%） | — |
| n ≥ 10 的模型中平均 R 最佳（且平均 R > 0） | 2% | 信号中标注「⭐ 优先」 |
| 其余平均 R > 0 | 1.5% | — |
| 平均 R ≤ 0 | 1% | — |
| n ≥ 15 且 PF < 0.8 | **暂停** — 信号不再发到 Telegram | 滚动 PF ≥ 1.0 时解除暂停 |

若一次运行产生多个信号，权重更高的模型信号先发；若日限额（每天 4 个信号）只剩一个位置——就选它。日限额 −6.7% 按每个信号的实际风险计算。每个**周一**（UTC 首次运行）推送一条简短周报：每个模型的 n、WR、R、PF、当前风险和状态。所有阈值在 `settings.json` 的 `weighting` 块（`window_trades`、`fallback_days`、`min_trades`、`priority_risk_pct`、`positive_risk_pct`、`nonpositive_risk_pct`、`pause_min_trades`、`pause_pf`、`unpause_pf`、`default_risk_pct`、`weekly_summary`）；可用 `enabled: false` 或变量 `WEIGHTING_ENABLED=0` 关闭（则处处固定 2%）。

**信号长什么样**（示例）：

```
🟢 交易信号 [B] — LONG
DOGE-USDT · 1h
入场 ≈ 0.15 (下一根K线开盘价; 市价单或附近限价单)
止损: 0.144 (−4.00% 相对入场价)
止盈: 0.162 · RR 2.0
仓位: 95.24 DOGE ≈ $14.29
保证金 5× $2.86
风险: $0.60 (0.75% 于 $80)
模型: BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H · 权重 0.75% 风险
评级 B · 评分 5/9
BTC 4H: RANGE
阶段: 起步期 3/10, 风险上限 1%
出场 按时间: 24 根K线 (~24 小时)，如果没有 止盈/止损
BingX 最小下单量未校验（无合约数据）— 请在 App 内确认
机器人不会自动下单: 决策与执行由你负责。请立即设好止损。
```
(完整阶段（10 笔已平仓信号之后）：「阶段: 完整风险 (≥10 笔已平仓), 风险上限 2%」，多单(LONG) 权重 1.5% → 风险 $1.20。)

修改参数：编辑仓库根目录的 `settings.json`（`deposit_usd`、`risk_pct`（风险上限）、`max_leverage`、`min_stop_pct`、`daily_loss_limit_pct`、`max_signals_per_day`、`active_models`），或在 workflow 中设置环境变量 `DEPOSIT_USD`、`RISK_PCT`、`ACTIVE_MODELS` 等。

### 只扫描 Binance 可下单的币种（`binance_symbols_only`）

默认开启（`settings.json → binance_symbols_only: true`，环境变量 `BINANCE_SYMBOLS_ONLY=0` 可关闭）：扫描宇宙在 BingX 合约清单之上叠加 **Binance USDT-M 永续白名单**（`binance_perp_filter.py`，公开 `GET /fapi/v1/exchangeInfo`），只保留两边都有对应永续合约的币种（含 `1000SHIB` 这类 1000X 变体映射，`SHIB` 视为可下单）。这样发到 Telegram 的信号都能在 Binance 找到对应永续下单。要点：

- 白名单缓存在 state（`binance_perp`，每天最多刷新一次）；GitHub runner 的 IP 被 Binance 拒（HTTP 451/403）时沿用旧缓存，仍不可用则使用仓库内的快照文件 `binance_perp_whitelist.json` 兜底（提交在 main，state 同步会排除该文件），从未成功获取过则不过滤（fail-open，扫描照常并在 `universe_info.binance_symbols_only` 标记 `BINANCE_WHITELIST_UNAVAILABLE_FAIL_OPEN`）；
- 已有纸面仓位跟踪的币（pinned）即使不在 Binance 也继续扫描，保证模拟仓位能正常走到平仓；
- 被排除的币种会记录在 `universe_info.binance_symbols_only.excluded_bingx_only`，并可核对被过滤掉的都是 Binance 未上市的合约；
- 想在本地随时刷新快照（Binance 增删合约后建议偶尔更新一次）：`python binance_perp_filter.py refresh`，然后提交 `binance_perp_whitelist.json`。

> 信号可能稀少且成批出现：约 3 周的纸面日志显示，经过滤后平均每天约 0.8–2.5 个信号（限额 4/天），但大多数日子没有信号（21 天中只有 7 天有信号），而在暴跌日会一次来很多（所以有每天 4 个的限额）。

### 只读访问 BingX 账户（可选）

如果仓库 Secrets 里有 `BINGX_API_KEY` 和 `BINGX_SECRET_KEY`（**只读**密钥，无交易/提现权限），扫描器会连接 USDT-M 合约账户并**只读**使用：
1. **仓位大小**按账户真实权益计算（不可用则用设置中的 `deposit_usd`）；信号中显示「BingX 余额: $…」。
2. **风险起步期**统计自 `account.count_trades_since`（默认 2026-12-10 UTC）起的真实已平仓交易；API 不可用时回退到已平仓信号，与之前一致。
3. **硬性日限额 −6.7%** 按 UTC 当日真实 PnL（已实现 + 手续费 + 资金费 + 未实现）计算，不可用时回退到原评分方式。
4. **已持仓币种**会被跳过（不把币种写进日志）。

安全方面：HTTP 客户端（`bingx_account.py`）**只发 GET**，且只访问 4 个白名单路径（`user/balance`、`user/positions`、`user/income`、`trade/allFillOrders`）；任何其他路径/方法（下单、杠杆、保证金、划转、提现）都会在**发送前**报错（测试见 `tests/test_bingx_account.py`）。仓库是公开的，因此密钥、签名、余额、持仓和 PnL **不会打印和保存**（不进日志、不进 `state` 分支、不进 `public_signals_latest.json`）；日志里只有形如 `account: ok` / `account: unavailable (api_100419)` 的状态。账户数值只会出现在发给你的 Telegram 消息里。没有密钥、密钥错误或绑定了其他 IP（GitHub Actions 的 IP 会变化——不要开启 IP 白名单）时，扫描器照常工作，并每天一次推送「BingX 只读: 不可用 (原因)」。关闭方式：`settings.json → account.enabled: false`。

### CVD 订单流代理（仅纸面，不拦截信号）

**这不是真正的 footprint。**数据源是无密钥的 Binance 公开 K线：*taker buy volume* 字段 → K线增量 = `2·takerBuy − volume`（市价买入减市价卖出，以币计），CVD = 累计和。主机顺序：Binance USDT-M 合约（`fapi.binance.com`），然后现货公开镜像（`data-api.binance.vision`）——以防 runner 的 IP 无法访问合约主机。BingX 公开成交（`/quote/trades`）只返回最近约 1000 笔成交（几分钟），无法据此构建 4–24 小时窗口——因此不使用。限制：这是 Binance 的量（不是 BingX）；没有 K线内价格级别的增量；在 Binance 没有交易对的币（部分小币）没有数据——那时只省略标注。

1. **标注**每个信号（live、未发送的 C/B 和 paper-only）：`cvd_slope` = `window_hours` 窗口内 ΔCVD（12 小时；15m 或 1h K线）/ 窗口成交量（−1…1）；`cvd_div` — `BEARISH`（价格涨 ≥ 0.3%，CVD 下跌）/ `BULLISH`（相反）/ `NONE`；`cvd_agree` — `AGREE`/`DISAGREE`/`NA`（CVD 与交易方向一致或相反）。写入 `state.json` 和 `stats/summary.json`（`by_cvd_agree`、`by_cvd_div`）——以便日后检验「CVD 一致」是否提升 PF。**live 信号不会被 CVD 拦截。**
2. **模型 `CVD_DIVERGENCE_REV_1H`**（paper-only，双向，不发 Telegram，不占名额和日限额）：价格创出新的摆动低点（摆动 = 两侧各严格 2 根K线的极值，窗口 36 根K线），而该摆动处的 CVD 高于前一个摆动（背离 ≥ 0.3 倍平均小时成交量）——看涨背离（对高点是镜像的看跌背离）。入场 — 突破摆动后K线最高（最低）价并按反转方向收盘的 1h-K线（前一根K线尚未突破）。止损失于摆动 ± 0.15 ATR（≥ 2%，否则跳过），止盈 RR 2，按时间出场 24 根K线。
3. **Actions 预算：**CVD 只对扫描器的前 `scan_symbols_max` = 12 个币种和有信号的币种计算，每次运行最多 `max_fetches_per_run` = 40 次请求和 `time_budget_s` = 60 秒；按运行缓存；连续 3 次失败且无成功后，本次运行禁用 CVD。无数据 — 跳过且不报错（原因在 `public_signals_latest.json → cvd.errors`）。关闭方式：`settings.json → cvd.enabled: false`。

### BingX 组合（只读）：交易、与信号的匹配、平仓通知

- 每次运行只读取白名单 GET：`/user/positions`（未平仓）和 `/trade/allFillOrders`（最近 ≥7 天/自起始日期的成交）。在内存中从成交聚合出交易（入场、数量、入场/出场价格、含手续费的 PnL；支持 one-way 和 hedge 模式）。
- **与信号匹配**：同币种、同方向，入场时间在信号发送后 ≤ 2 小时（`account.match_window_hours`），入场价偏差在 1% 内（`match_price_tol_pct`）；最近的对优先，一个信号对应一笔交易；其余视为「手动」。匹配到的交易按信号止损计算 R。为此，`sent` 中保存信号本身的 方向/入场价/止损价（公开市场数据，不是账户数据）。
- **Telegram**：日报告中的「💼 组合」部分（未平仓：币对、方向、入场、数量、uPnL；近 24 小时已平仓交易及模型和结果；各模型的真实汇总）以及平仓时的简短消息。
- 真实已平仓交易（非订单）为风险起步期计数器提供数据；当日真实 PnL 用于风控保护/限额（同前）。
- **隐私与去重**：账户数据绝不写入 state/日志/文件。为了「每笔平仓一条消息」，state 中只保存一个定长 64 的不透明列表 `HMAC-SHA256(BINGX_SECRET_KEY, 交易 id)[:20]`，并以随机值填充（长度不泄露交易数量，不含时间和金额；没有密钥无法反推哈希）。带 `PRIVATE:` 前缀的通知键不写入 `state.notified`（那里会出现时间）。通知窗口 — 最近 3 小时的平仓；首次运行不回溯发送。API 不可用时 — 该部分和通知直接跳过。

### 日内风控保护与日报

- **风控保护（UTC 日，`settings.protection`）**：当日结果按 BingX 真实 PnL（已实现 + 手续费 + funding + 未实现）计算，无账户时按已发送信号的纸面评分计算。≤ −2%（`reduce_at_pct`）→ 当日剩余信号风险 ×0.5（`reduce_factor`），信号中显示「风控保护: 风险 ×0.5」；≤ −3%（`stop_at_pct`）→ 在下个 UTC 日之前不再发送信号（一条通知 `🛑 风控保护…`）；硬性日限额 −6.7% 保留为备用（应对滑点；若立即越过，只推送一条限额通知）。
- **日报（`daily_report_telegram: true`，`report_every_days: 1`，可设为 2）**：在 00:00 UTC 后首次运行发送一次，只发 Telegram。内容包括：该期信号（TP / SL / 按时间 / 持仓中）、已平仓 live 的 R 和 $ 结果（该期 BingX 真实 PnL 及自 `account.count_trades_since` 起的结果，若账户可用；否则按纸面模型评分）、余额、最好/最差的 live 模型（n、R、PF）、起步期阶段、已触发的风控保护、纸面模型 Top3。state 中只写 R 和纸面评分 $（不含账户数据）以及风控保护的粗粒度标志（多少信号按 ×0.5、是否发生过停止）。

### Paper-only 扩展：动量组合、funding、OI 模型（永不发到 Telegram）

以下全部为纸面：不占 live 信号名额/预算，周报中标记为 `[paper]`。数据来源为无密钥的 BingX 公开端点。

- **MOMENTUM_LS_PORTFOLIO**（`momentum_ls.py`）：每 5 天（`momentum_ls.rebalance_days`，以 00:00 UTC 为界；之后首次检查）其宇宙 = **所有** 24h 报价量 ≥ $300k 的 BingX USDT 永续（低阈值 `min_quote_volume_usd`，不截取「Top-N」；排除 TradFi/稳定币；目前约 100–150 个币）。Score = 已平仓日 K线 14/28/56 日收益率均值，跳过最近 1 天。做多 Top5，做空 Bottom5，等权。每边手续费 0.05% + funding。日 K线仅在调仓日以线程池加载（约 15–30 秒），进度缓存在 state（`pending`，公开价格）：若超出 `time_budget_s`，下次运行继续——币对数量不裁剪。`state` 中只存市场数据（入场价、从 100 开始的虚拟资金）。
- **Funding 标注**（`deriv_data.py`，`settings.funding_filter`）：每个 live/paper 信号获得 `funding_pct8h`（按 `fundingIntervalHours` 归一化到 8 小时）和 `funding_pass`：LONG 在 funding > 0.05%/8h 时不通过（≈年化 55%；可选 `long_max_annualized_pct`，例如 40），SHORT — 在 funding < 0 时不通过。`enforce_live: false` — live **不被拦截**；PASS/FAIL 统计 — `stats/daily|summary.json`（`by_funding_pass`、`funding_all`）和周报。要启用 live 拦截 — `funding_filter.enforce_live: true`（原因 `FUNDING_FAIL_LONG/SHORT`）。
- **BREAKOUT_OI_VOL_4H**（双向，paper）：4H 收盘突破 20 根K线唐奇安通道，成交量 ≥ 20 根均量的 1.5 倍，1–3 根 4H K线内 OI 增幅 ≥ 2%（自有 OI 快照序列，见下）；止损 = （突破 K线 对侧边缘、1.5 ATR）中更远者，不小于 2%（否则跳过），RR 2，按时间出场 12 根K线。
- **OI_PRICE_EXPANSION_REAL_OI_SHORT_1H / _LONG_1H**（paper）：与 live 代理相同思路，但基于真实 OI。SHORT：K线下跌 ≥ 0.5%，OI ≥ +1%，成交量 ≥ 1.4×。LONG 镜像：创 24 根K线新高 + OI 上升 + 1h 上升趋势（EMA20 > EMA50，close > EMA50）；BTC 状态自动记录（`regime`）。live 模型 `OI_PRICE_EXPANSION_PROXY_SHORT_1H` 未改动。
- **真实 OI**：BingX 公开接口只提供当前快照，没有历史。因此每次运行（约每 15 分钟）抓取 12 个高流动性币种的 OI（`deriv.oi_symbols`，约 13 秒）存到 `state.oi_series`（40 小时）。OI 模型启动后的最初几小时会给出 `OI_SAMPLES_MISSING` — 在序列积累之前；cron 缺跑时只是不生成信号。OI 变化取值时对 K线收盘时间容差 ±14–30 分钟。

### t38–t42：标注、复盘、强平、杠杆（若非特别说明，永不拦截）
- **余额 → 风险 → 仓位**：信号中显示「余额 $X → 风险 $Y (p%) → 仓位 $Z (N 个币), 保证金 L× $M」（余额 = BingX 真实权益，若可用；否则「本金（设置值）」；风险已含起步期和风控保护乘数），接着是「杠杆 L× (逐仓) · 保证金 $M · 强平 ≈ P」。
- **CVD**（`cvd_flow.py`、`cvd_trades.py`）：4 小时和 24 小时 — Binance taker-buy K线（fapi → data-api.binance.vision），60 分钟短期流 — 1m K线（1 次请求）→ aggTrades → BingX 公开成交；哪个数据源供数会写入日志（`cvd: …`）。信号中的标注如「CVD 4h ↑ 一致 · 1h ↓ ⚠️」和周报中的 agree/disagree 计数。
- **4H 过滤标注**（`filters4h.py`）：EMA50/EMA200、RSI14（LONG >75 / SHORT <25 — ⚠️）、基于已加载 4H K线的 Supertrend(10,3)；显示行「4H: EMA50 ✅ EMA200 ❌ RSI 58 ✅ ST ✅」。所有标志（ATR、funding、CVD、BTC 冲击、评级、4H）都写入信号记录；周报 what-if 表（通过/未通过者的 n 和 PF）覆盖 live+paper。
- **「只做主流币」模式**（`majors_only`）：可手动 `manual`，或在 BTC 冲击/UTC 当日风控保护触发后自动开启（仅 live；不影响 paper）。
- **按时间出场提醒**（`time_exit_alert`）、**带建议的模型周度评级**（`ranking`，本身不改任何设置）、**亏损信号后的「📝 复盘」**（`review.min_loss_r`；只摆事实：到止损经历的时间、哪些过滤器与之相悖、BTC 走势、评级、与匹配 BingX 交易对比的滑点）以及高频原因的周报。
- **强平**（`liquidations.py`，OKX 公开数据；备选 — BingX OI 骤降）：15 分钟窗口提醒，每天最多 2 条：「强平 多单(LONG) → 可能继续下行 → 关注 空单(SHORT)」/ 空单(SHORT) →「上行 → 关注 多单(LONG)」，附金额和顶部币种。纸面模型 `LIQ_CONTINUATION_15M`（顺势级联方向）和 `LIQ_REVERSAL_15M`（确认K线后反向），止损按 ATR / 位于级联极值之外，RR 2，8 根K线。
- **NEWS_IMPULSE_15M**（paper，双向，`news_impulse`）：15m 脉冲 ≥2%（主流）/ ≥4%（山寨），或实体 ≥2×ATR 且涨跌 ≥1.5%，成交量 ≥ 20 根均量 3 倍，OI 上升（若序列存在）；在 1–4 根K线内首次 38–50% 回撤处入场，止损失于脉冲 K线 低/高点之外，RR 2，按时间出场 8 根K线；不适用最小止损 2% 规则，实际止损 % 照常记录。
- **出场模式 `exit_mode`**（live 默认 `partial_be`；`pyramiding` | `plain`）：
  - `partial_be` — 在 +1R（1:1）平掉 50% 并把止损移到保本（入场 + 手续费）；剩余部分走向原止盈或按时间出场。信号中显示「✂️ 达到 X (1:1): 平仓 50%, 止损移至保本 Y」，达到 +1R 时推送一次提醒。权重/统计的结果核算：0.5×(+1R 减去手续费) + 0.5×(剩余部分结果)。按已收盘 K线模拟（`exit_sim.py`）：K线内先止损、后止盈、后触发器；移损从下一根K线生效。
  - `pyramiding`（仅评级 A，代码保留，live 关闭）：+1R 时加仓 1（止损在保本，加仓风险为初始的 0.5×），+2R 时加仓 2（整体止损移到 +1R，再加 0.5×）。不变量：分配的总风险 ≤ `pyramiding.max_total_risk_pct`（full 2.5%，ramp 1.25%；`fit_to_cap` 时加仓缩减到剩余额度，否则跳过），加仓后的敞口风险 ≤ 初始风险，名义值上限 = 余额 × 杠杆，合并仓位的强平位于止损 + 缓冲之外；日结果 ≤ −2%（风控保护）时不加仓。信号中显示「➕ 加仓 1/2: 达到 X (+1R/+2R) → 止损 …, 加 N 个币 (~$Z)」，触发时推送提醒「可以加仓 …」。**所有部分的止盈 — 原始止盈。**
  - Paper：每个平仓的 A 级信号都按三种模式核算（`r_plain`/`r_pbe`/`r_pyr`），周报中「⚖️ 出场模式」— R 和 PF。
- **连胜**（`streak_boost`）：连续 3 笔盈利平仓交易后（R>0；优先用匹配到的 BingX 交易，否则用已发送信号），风险 = 当前阶段 ×1.5（起步期 1%→1.5%，完整阶段 2%→2.5%），硬上限 2.5%；亏损（R<0）重置连胜；接近零的按时间出场（|R|<0.1）既不延长也不重置连胜；风控保护期间（日结果 ≤ −2% 或暂停中）不生效。信号中显示「连胜 3✅ → 风险 1.5%」。

### 信号评级 A / B / C

对每条通过过滤的信号计算评分（0–9 分）：**模型/PF**（最高 4：⭐ 优先 3，n≥10 且 avg R>0 — 2.5，n≥10 且 avg R≤0 — 1，不足 10 笔 — 2；低优先级模型不超过 1.5；PF ≥1.5 / <1.0 加减分）、**BTC 4H 状态**（最高 2：与信号同向 2，RANGE 1）、**RR**（最高 1：≥2 — 1，≥1.5 — 0.5）、信号 K线相对 20 根均量的**成交量**（最高 1：≥1.5× — 1，≥1.2× — 0.5）、**止损**（最高 1：2–6% — 1，10% 以内 — 0.5）。阈值在 `settings.json → grading`：**A ≥ 6.5，B ≥ 4.5，其余 C**。字母显示在信号标题中。**A 和 B 会发送，C 不发送**：C 写入纸面日志（`virtual`）并按结果统计（以便检验筛选是否值得）。设置 `only_a_signals`（默认 `false`）：若为 `true`，只把 A 发到 Telegram，B 按 C 处理。名额不足时的顺序：原始模型 → 评级 A → 模型权重 → 评分。

### 按时间出场

如果止盈和止损在模型时间框架的 N 根K线内（`settings.json → time_exit.bars`：15m — 48，1h — 24，4h — 12；单模型可用 `bars_by_model`）都未触发，则按该 K线收盘价平仓，结果计入 `time_exit`（进入日志、`by_exit_reason` 统计和自适应权重，与普通 R 一样）。这**取代**了公开版中各模型原先的持仓期限（例如 `MTF_LAB_WEEKLY_FLIP_SHORT_1H` 原为 72 根K线）。信号中显示：「出场 按时间： 24 根K线 （~24 小时），如果没有 止盈/止损」。

### 统计与报告

每次运行都会更新 `state` 分支中的：`stats/daily/YYYY-MM-DD.json`（已发送 / 按原因拦截、评级计数、按模型/评级/出场原因的已平仓结果、paper-only 单独统计）和 `stats/summary.json`（滚动汇总：按模型和评级的 R/PF、未发送的 C/B、按状态/冲击/ATR 切分的 paper-only、14 天拦截统计）。周一的周报包含按评级的拆分。Telegram 日报 — `daily_report_telegram`（默认 `false`；为 `true` 时在 00:00 UTC 后首次运行发一条简短消息）。默认不会有多余的 Telegram 噪音。

## 内部有什么

- `scanner.py` — 入口点（每次运行一轮；重复由调度器负责）。
- `public_signals.py` — 新的 Telegram 层：模型列表、过滤、仓位计算、上限。
- `settings.json` — 设置（见上）。
- 约 58 个 `*.py` 模块 — 策略、纸面日志、市场状态（仅 Python 3.12 标准库，`requirements.txt` 为空）。
- `cmc_rank_snapshot.json` — 旧的冻结 CMC 排名，仅停用的 KASKAD 模型需要；过期是正常的。
- `profit_review_watchlist.json` — 初始空注册表（没有它扫描器无法从空状态启动）。
- `tests/` — 单元测试（`python -m unittest discover -s tests`），Actions 中不运行。
- `.github/workflows/skan.yml` — 调度与状态保存。`PATCHES.md` — 相对原始扫描器的变更清单。

仓库中没有密钥、令牌、账户数据和个人历史。机密只存放在 GitHub Secrets 中。

## 配置（一次性）

1. **仓库设为公开**（Public）— 公开仓库的 Actions 分钟数免费且不限量。
2. **上传文件**：将压缩包中的所有文件和文件夹上传到仓库根目录，包括隐藏文件夹 `.github`
   （网页上传：Add file → Upload files；若 `.github` 文件夹未上传成功，请通过 Add file → Create new file 手动创建 `.github/workflows/skan.yml` 并粘贴内容）。
   或通过 git：
   ```bash
   git clone https://github.com/prokreker565-maker/crypto-signal-scanner.git
   cd crypto-signal-scanner
   # 把压缩包内容复制到这里（包含 .github 文件夹）
   git add -A && git commit -m "Initial clean public scanner" && git push
   ```
3. **Secrets**：Settings → Secrets and variables → Actions → New repository secret。恰好需要两个：
   - `TELEGRAM_BOT_TOKEN` — @BotFather 给出的机器人令牌；
   - `TELEGRAM_CHAT_ID` — 你的 chat id（数字；群组以 `-` 开头）。在等待信号之前，先给机器人发一条任意消息。
4. **权限**：Settings → Actions → General → Workflow permissions → **Read and write permissions** → Save。
   这是 workflow 保存状态（`state` 分支）所必需的。`skan.yml` 中已包含 `permissions: contents: write`。
5. **启用 Actions**：Actions 选项卡 → 如果 GitHub 提示，点击「I understand my workflows, go ahead and enable them」。
6. **首次手动运行**：Actions →「Futures price scanner (read-only)」→ Run workflow（`main` 分支）。
   在配置了 Telegram 的情况下首次成功运行后，会收到一条「Telegram 连接测试成功」消息。之后只有三个模型出现信号时才会收到消息。

## 工作原理

- 调度：`7,22,37,52 * * * *`（UTC）— 每 15 分钟一次，与 K线边界错开。GitHub 的 cron 是「尽力而为」，可能延迟数分钟。
- 每次运行：`python scanner.py` → 拉取 BingX K线 → 策略 → 纸面日志 → 把新信号发到 Telegram。
- **运行间状态**（纸面交易日志、防重复通知的 `state.json`、`latest.json`、`paper_log.json` 及其他 `*.json`/`*.txt`）保存在单独的 **`state`** 分支：每次运行结束时 workflow 创建一个提交并强制替换该分支。历史不会累积，仓库不会变大。下次运行开始时从该分支拉回状态。该分支是公开的——里面只有纸面信号和市场数据，没有个人数据。
- 如果 `main` 超过 30 天没有提交，workflow 会自己做一个空的「keepalive」提交：公开仓库在 60 天无活动后 GitHub 会关闭调度（按实践描述，github-actions 向 `main` 的提交会重置该计时器；GitHub 官方未说明哪些事件算「活动」）。如果调度还是被关闭了——Actions → 选择 workflow → Enable workflow。

## 如何验证

- **Actions** 选项卡 → 最近一次运行 → 步骤「Read-only market scan」：日志末尾有一行类似 `Scanned N frames, failed M; alerts sent K; Telegram configured`。
  如果 Telegram 未配置，会显示 `Telegram NOT configured` — 检查 secret 名称。
- 如果没有信号、没有消息：这是正常的（见上面的评分说明）。跳过原因：`state` 分支的 `public_signals_latest.json` 和「Read-only market scan」步骤日志中的 `PUBLIC SKIP` 行。
- 最近一轮的数据：`state` 分支中的 `latest.json`、`SCANNER_REPORT.txt`。

## 如何停止

- 临时：Actions → 选中 workflow → 「…」菜单 → **Disable workflow**。
- 永久：删除 `.github/workflows/skan.yml` 文件或整个仓库；在 Settings → Secrets 中删除机密。

## 私有仓库的建议

如果你还留有一个带账户监控的私有仓库，请降低运行频率（例如每小时一次）：私有仓库的免费分钟数为每月 2000 分钟。
公开扫描器不消耗该额度。

### t46u：按需账户摘要与「转正候选」
- **账户摘要。**workflow 中有一个入口 `account_report`（boolean，默认 `false`）。带 `account_report=true` 的 workflow_dispatch 运行**不扫描市场**，也不保存 state：只执行 `account_report.py`，它向 Telegram 发送一条「💼 BingX 账户 (只读)」消息 — USDT-M 权益和可用余额、未实现 PnL、未平仓持仓（币对、方向、数量、入场、标记价、uPnL、杠杆、强平价（若 API 返回））、近 7 天已平仓交易（币对、方向、北京时间、数量、入场 → 出场、已实现 PnL、匹配的信号/模型或「手动」）以及 7 天汇总。日志中只写 `account_report: sent` 或 `account_report: error (<code>)`。按调度（cron）则一切照旧。
- **转正候选**（`promotion`，`mode: suggest`）。周一摘要中的「🎓 转正候选」块：PF > 1.3、已平仓 n ≥ 25 且纸面历史 ≥ 14 天的 paper 模型；显示胜率和「⚠️ WR < 45%」标记。另有「几乎就绪」（PF > 1.3，但 n 为 15–24 或历史不足 14 天）。这只是建议：启用需手动，把模型加进 `active_models` 并从 `paper_only_models` 移除。`auto` 模式未实现。

### PUMP_FADE_SHORT_15M_1H — 「弱背景拉升后的回落」（仅纸面）
- 拉升：从局部低点到后续高点的涨幅 ≥ 15%（30%+ 也算），两点之间 2–8 小时（15m K线）。宽广宇宙：所有成交额 ≥ $300k 的 BingX USDT 永续；先按行情（high24h/low24h − 1 ≥ 15%）预筛，然后只对入选者拉 15m K线（最多 70 个，线程池，预算 45 秒）。
- 弱势扳机（最近一根已收盘 15m 或 1h K线）：需要**3 个特征中的任意 2 个**（`pump_fade.min_signs` = 2）：（1）阻力位回落（拉升最高点或近期 swing 高点）：上影线 ≥ 区间 50%（`wick_frac`）或收盘跌回价位之下；（2）扳机前 3 根K线的均量 < 拉升段均量的 75%（`vol_decline_ratio`，原为 60%）；（3）看跌 K线（close < open）且收在区间下半部。此前要求三个全部满足。触发特征写入 `trigger_signs`。
- 入场 — 触发后的空单(SHORT)；止损在拉升最高点上方 + 0.3%，但不小于 2% 距离；目标 1R（`pump_target_1r`）和 2R（日志止盈）；按时间出场 — 按时间框架的既有规则。
- 标注（不拦截纸面入场）：`launchpad_high_vol`（ATR% 1h ≥ 4 或日 K线历史 < 60），`new_listing`（新上市），`would_block_regime` / `would_block_shock` — BTC 4H 状态过滤和 BTC 冲击会如何决策。参与周一评级和「转正候选」；出场模式 plain / partial_be / pyramiding 也为其计算。

## VWAP_RANGE_REV_1H — 「震荡市中回归 VWAP」（仅纸面）

该模型**永不发到 Telegram，也不会成为 live**；只参与纸面统计、周一评级和「🎓 转正候选」块。它是独立模型，不要与 `ROLLING_VWAP_REV_SHORT_15M` 混淆。

规则（已收盘 1h K线，多单(LONG) 和空单(SHORT)，宽广宇宙 — 所有成交额 ≥ `min_quote_volume_usd` = 300,000 USDT 的 BingX 加密-USDT 永续）：
- **VWAP** — 最近 12 根K线（含信号K线）典型价 (H+L+C)/3 的成交量加权均值。
- **σ** — 同样 12 根K线的**成交量加权**标准差（典型价 − VWAP）：√(Σv·(tp−VWAP)² / Σv)。
- **震荡**：72 根K线的考夫曼效率系数 < 0.10：|close_now − close_72_ago| / Σ|Δclose|。
- **入场**：close > VWAP + 1σ → 空单(SHORT)；close < VWAP − 1σ → 多单(LONG)。按K线收盘出信号；纸面日志在下一根 1h K线开盘入场（与其他模型一致）。每个币种在该模型下只保持一个未平仓仓位（有未平仓/待入场记录时日志不再登记）。
- **止盈** = 信号时刻的 VWAP（固定值；日志的「2R」策略不适用于此模型）。**止损** = 入场 ∓ 1.5 × |入场 − 止盈|（风险为到目标距离的 1.5 倍，回报 0.667R）。
- **最长持有** 48 根 1h K线，之后按时间出场。
- 最小止损 2% 规则**不适用**。标注（不拦截纸面入场）：`stop_below_live_min`（止损 < 2%）、`would_block_regime` / `would_block_shock`（BTC 过滤会如何决策）。这些标注取自同样的 `block_btc_4h_regimes_short` / `_long` 设置：对空单(SHORT)，`would_block_regime` = true 仅当 `UNKNOWN`（TRANSITION 不再视为拦截）；对多单(LONG) — TRANSITION / UNKNOWN / DOWNTREND。
- 手续费和滑点 — 与其他纸面模型相同。
- 出场模式对比：`plain` 总是计算；`partial_be`（+1R 时部分止盈）在这里几乎永远不会触发，因为止盈 = 0.667R < 1R — 结果与 plain 相同。该模型不计算金字塔加仓。
- 设置：`settings.json` 中的 `vwap_range`。运行日志行：`vwap_range: status=… universe=… checked=… candidates=… seconds=… by_status=… errors=…`。

## 评级 B 空单(SHORT) 在 BTC 4H TRANSITION — only_a_signals 的 live 例外
- 设置 `b_short_transition` = `{enabled: true, regimes: ["TRANSITION"], risk_cap_pct: 1.0, max_leverage: 5}`。如果启用了 `only_a_signals`，评级 **B**、方向 **SHORT**、BTC 4H 状态属于 `regimes` 的信号仍然会发送（经过其余过滤之后，评级不变）。其他 B、所有 C 和所有 LONG 依旧不发送（B/C 留在纸面记账中）。
- 风险限制为 `risk_cap_pct`（在模型权重、风控保护 ×0.5 和连胜加成之后——不会超过 1%），杠杆 ≤ `max_leverage`（5×），逐仓保证金，强平校验照常。
- 计入 `max_signals_per_day` 限额、当日风控保护（−2%/−3%/−6.7%）和连胜。当日统计中有 `sent_b_transition` 计数器，记录带 `b_transition: true`。
- Telegram 中：标题「交易信号 [B · TRANSITION · 风险 1%] — SHORT」和一行「⚠️ 例外: 评级 B 做空, 当 BTC 4H TRANSITION …」。

## BingX 100410 限频时的请求重试（`http_retry.py`）
- BingX 会返回 HTTP 200 + `{"code":100410,"msg":"请稍后重试"}` — 以前 pump_fade/vwap_range 把它当作错误。现在 `scanner.http_json` 对 `open-api.bingx.com` 的 GET 请求最多重试 3 次，间隔 1/2/4 秒（+ 最多 30% 抖动）。每次运行的休眠预算为总计 120 秒（线程共享预算），因此运行仍保持在 15 分钟周期内。若限频未解除，返回最后一次响应（同以前）。仅 GET；POST 和其他交易所不重试。日志新增行 `bingx_retry: retries=… recovered=… exhausted=… slept_s=…`。已移除 `fetch_bingx` 中的自有重试（避免尝试次数翻倍）。

## ROLLING_VWAP 和 WEAK_BREAKDOWN：起步期即 1% 风险（2026-12-11）
- 标志 `risk_ramp.exempt_low_priority_models` = `["ROLLING_VWAP_REV_SHORT_15M", "WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER"]`。这两个 live 模型不受起步期削减：其上限保持 1%（起步期内原为 0.5%）。其余模型起步期照旧削减（×0.5）。清空列表即恢复原行为。
- 它们的上限始终是 1%：连胜加成（×1.5）后风险同样按各自上限限制（1%；无标志的起步期为 0.5%）。当日风控保护（−2%）仍可降低其风险。
- 已保存的权重：若低优先级模型保存的权重低于其当前默认值（例如起步期时期的 0.5%），每次运行都会提升到默认值；暂停中的模型不动。权重重算签名现在包含生效的 `low_priority_models`。

## 手动交易、仓位中的手续费、持仓监控（2026-12-11）
所有 BingX 账户数据仅在运行内存和 Telegram 中。`BINGX_API_KEY`/`BINGX_SECRET_KEY` 已接到**每次**运行的扫描步骤（不只是 `account_report` 时），所以以下功能每 15 分钟都有效。仅白名单内的签名 GET；机器人不下单、不挪单、不平仓。

### 1. 起步期、连胜和风控保护中的手动交易
- **起步期：**统计自 `account.count_trades_since` = 2026-12-10 起的真实已平仓 BingX 交易数（一笔交易 = 从零仓位到回到零仓位，手动与信号交易一视同仁）。前 10 笔 — 风险 ×0.5（1%），之后 2%。机器人的信号交易和手动交易是同一个账户交易，所以不会重复计数：账户可用时信号不加进计数器。
- **连胜（×1.5，上限 2.5%）：**按自起始日期起的已平仓账户交易计算。匹配到机器人信号的交易贡献其 R；手动交易按净 PnL（含手续费）的正负判胜负，零为中性。账户可用但尚无已平仓交易时，连胜为 0（以前会用信号代替）。
- **当日风控保护（−2% / −3% / −6.7%）：**按当日相对权益的真实 PnL（已实现 + 手续费 + funding + 未实现）计算——这包含手动仓位（例如一个未平仓 BTC 仓位转亏时会计入）。
- **public state 中保存什么：**只有 `ramp.acct_count` — 一个整数（某次运行 BingX 不可用时的备用值；不含金额、币种、ID、时间）以及原有的不透明 HMAC 哈希列表（用于一次性通知）。其余一切每次运行都从 BingX 重新计算。

### 2. 仓位计算中的手续费（`fees`）
`fees = {enabled: true, taker_fee_pct: 0.05, slippage_pct: 0.05}`：仓位按「止损亏损包含佣金（入场 + 经止盈出场，2 × 0.05%）和滑点余量（2 × 0.05%）等于目标风险」来计算：`数量 = 风险 / (止损% + 2·taker + 2·slippage)`。默认可变成本占比 0.20%（同以前的 `cost_pct`）。`fees.enabled=false` 恢复 `cost_pct`。Telegram 中：「含费风险 $X (Y%) [止损 $a + 手续费 $b]」。

### 3. 持仓监控（`position_watch`，仅 GET）
每次运行对每个 BingX 未平仓持仓（`positions` + `openOrders` + 价格）发 Telegram 提醒，每个持仓每个条件只提醒一次：
1. 没有止损（条件单 STOP*；持仓建立不足 `min_age_min` = 3 分钟不检查）；
2. 杠杆高于 `max_leverage`（10×）；
3. 价格达到 +1R（R — 相对入场价与止损订单的距离；若有止损缺失则用机器人信号的止损）→「平仓 50% 并将止损移至保本」；若止损已在保本 — R 无法确定，不提醒；
4. 价格距「入场 → 强平」路径不足 `liq_proximity`（30%）的强平价。
限额 `max_alerts_per_day`（6；超出的提醒顺延到次日，只要条件仍成立）。日志只写 `position_watch: positions_checked=N alerts=M orders=ok`。去重 — 不透明 HMAC 哈希列表（定长，与当日提醒计数配合）存于 `public_signals.pos_watch`；`PRIVATE:` 通知键不写入 state。
**限制：**BingX 的 `GET /openApi/swap/v2/trade/openOrders` 需要密钥具备「Perpetual Futures Trading」权限（读取订单）；如果密钥只有余额读取权限，止损检查不可用 — 不发送「无止损」提醒（以免误导），每日 BingX 部分不可用提示中会出现 `orders: <code>`。

## paper 模型的「转正提醒」（2026-12-11）
- 设置 `promotion_alert` = `{enabled: true, min_trades: 20, min_pf: 1.3, min_total_r: 0.0, min_r_without_best_day: 0.0, max_alerts_per_model: 5}`。`paper_only_models` 中的模型在满足以下条件时成为候选：已平仓纸面交易 ≥ `min_trades`、PF > `min_pf`、累计 R > `min_total_r` 且**剔除最佳 UTC 日历日**（按平仓时间）后的累计 R > `min_r_without_best_day`。
- 文案：「📈 转正候选：<MODEL> — N 笔交易，胜率 X%，+Y R，PF Z，剔除最佳单日 +W R。」以及「这不是交易信号。切换为实盘仅由你决定：系统不会自动做任何修改。」
- 每个模型一次；只有在模型之后不再满足条件又重新满足时才会再次发送。state 标记：`public_signals.promotion_alerted = {模型: {active, alerts, day}}`。live 模型列表和风险不变；该提醒不占每日 4 个信号的名额。

## 本金增长：风险阶梯、OI 提前 2%、金字塔加仓、移动止损、限价入场（2026-12-11）
以下全部只是 Telegram 建议和仓位计算；机器人不下单（BingX — 仅 GET）。每个功能都可用 `enabled` 标志关闭。
1. **按权益的风险阶梯** `equity_tiers = {enabled, bounds_usd: [100, 150], risk_pct: [2.0, 2.5, 3.0], drawdown_step_down_pct: 15, hard_cap_pct: 3.0, peak_lookback_days: 30}` — 仅在起步期（10 笔交易）之后生效：权益 < $100 → 2%，$100–150 → 2.5%，> $150 → 3%；模型权重按比例缩放。回撤 ≥ 峰值的 15% → 降一级。峰值每次运行**在内存中**从 BingX 收入历史（`/user/income`，REALIZED_PNL + 手续费 + funding，不含划转）按 `peak_lookback_days` 恢复，且不早于 `account.count_trades_since`；无历史 → 最低一级。峰值、权益和阶梯都不会写入 state/文件/日志（`public_signals_latest.json` 中只有设置和阶段上限，不含阶梯）。**每笔交易硬上限 3%**，含连胜加成（连胜上限 2.5% → 只有通过它才能到 3%）。低优先级模型 — ≤ 1%，B-空单(SHORT) TRANSITION 例外 — ≤ 1%，杠杆 A ≤ 10×，其余 ≤ 5× — 不变。信号中：「… 风险上限 3% · 风险档 3%」。
2. **OI 提前完整风险** `early_full_risk = {enabled, models: [OI_PRICE_EXPANSION_PROXY_SHORT_1H], grades: [A], min_ramp_trades: 5, risk_pct: 2.0}` — OI 的 A 级信号在起步期计满 5 笔交易后即获得 2%（3% 上限仍有效）。
3. **剩余仓位移动止损** `trailing_runner = {enabled, atr_mult: 2.0, atr_period: 14, max_runner_bars: {15m: 192, 1h: 96, 4h: 48}, keep_take: false, alert_step_r: 0.5}` — 在结果核算中（`exit_sim.simulate_trail`）：+1R 平掉 50% 后，剩余部分不再按时间平仓；止损先保本，然后「最优价 ∓ 2×ATR(14) 按模型时间框架」（从下一根K线起生效，不差于保本）。runner 进行中记录状态为 `runner`（结果未最终确定），结束后为 `closed`，带 `exit_mode: partial_trail`、`exit_reason: trail`；周报中新增模式 `partial_trail`。限制：按可得的市场 K线计算（最近约 500 根）；若长时间 runner 无K线，记录在 7 天后按 `partial_be` 关闭。
4. **持仓监控**（`position_watch`）：`pyramid_hint` — 仓位 ≥ +1R 且止损在保本或更好 → 「可以按相同数量加仓，总风险不超过初始风险」，数量 `qty_add ≤ qty × (R + side·(止损 − 入场)) / (side·(价格 − 止损))`（≤ `max_add_fraction` = 1.0 倍数量），每个持仓一次；`trail_hint` — +1R 后提示移动止损（自开仓起最优价 ∓ 2×ATR 1h，按公开 K线）以 ≥ 0.5R 的步长、带去重地提示。两者都计入每日 6 条提醒总限额。R 取自机器人信号的止损；手动仓位在止损移至保本后初始 R 未知 — 不给加仓提示。
5. **限价入场** `limit_entry = {enabled, atr_frac: 0.1, min_offset_pct: 0.05, max_offset_pct: 0.1, maker_fee_pct: 0.02, valid_bars: 2}` — 信号中给出比市价优 0.05–0.1% 的 post-only 限价（0.1×ATR 在此范围内），「挂单费 0.02% 代替 0.05%」，「若 2 根K线内未成交则取消」；数量按限价加入场 maker 手续费计算（经止损出场 — taker + 滑点），另有单独一行「市价单」测算。

## RS_LONG_VS_BTC_DOWN_1H — 「BTC 下跌时强于 BTC 的币」paper 模型（2026-12-11）
**仅纸面**（`paper_only_models`；不在 `active_models`，不发 Telegram，不占信号名额/限额）。按 BTC 状态的 live 多单(LONG) 拦截块（`block_btc_4h_regimes_long`）未变：状态/BTC 冲击以 what-if 标注（`would_block_*`）记录。升级 — 与其他 paper 模型一样通过「转正提醒」（≥20 笔、PF>1.3、R>0、剔除最佳单日 R>0）且仅由所有者决定。文件：`rs_long_vs_btc.py`（信号 + 扫描）、`rs_long_backtest.py`（回测）、`tests/test_rs_long.py`。

**规则**（已收盘 1h K线，BingX 公开 GET）：BTC 4H 状态 ∈ {DOWNTREND, TRANSITION}；币种 12 小时收益率 > 0 且跑赢 BTC ≥ 3 个百分点；BTC 同期 12 小时 ≤ −0.5%；信号 K线成交量 ≥ 24 根均量；close > EMA20；LONG，止损 = max(2%, 1.5×ATR14)，止损 > 10% 则跳过。结果核算同其他模型：+1R 部分止盈 50% + 剩余部分 2×ATR 移动止损（`trailing_runner`），日志手续费/滑点（每边 0.05%），未触发交易的按时间出场 — 24 根K线。宇宙 — 24h 成交额 ≥ $50k 的所有加密-USDT 永续（约 430 个；无 Top-N）。负载限制：每次运行最多 3 个新信号（按跑赢幅度择优），未平仓纸面 ≤ 25，每天 ≤ 24（`rs_long.max_new_per_run/max_open/max_per_day`）；每个小时 K线只运行一次。

**回测**（截至 2026-12-11 的 60 天，550 个 BingX 加密-USDT 永续，入场与日志一致 — 在观察到信号后的 K线开盘，含手续费；变体预先指定，未做参数搜索）：
| 变体 | 参数 | 交易数 | WR | 总 R | PF | 剔除最佳单日总 R |
|---|---|---|---|---|---|---|
| A_BASE | 12h，跑赢 ≥3 百分点，量 ≥1×，>EMA20 | 8102 | 42.2% | −1566 | 0.67 | −1716 |
| B_STRONG | 24h，≥5 百分点，量 ≥1.5×，>EMA20 | 2426 | 44.0% | −310 | 0.77 | −364 |
| C_STRUCT | 12h，≥3 百分点，量 ≥1×，突破 12 根K线 + higher-low | 3134 | 41.7% | −638 | 0.66 | −722 |
| D_BTC_FALLING | 同 A，且 BTC 12h ≤ −0.5% | 4312 | 41.9% | −794 | 0.68 | −877 |
对照「BTC DOWNTREND/TRANSITION 下的任意多单」：48,658 笔，PF 0.62，平均 −0.22R — 跑赢过滤只带来小幅改善，并非正收益。
在 live 扫描限制下（每小时 Top3、未平仓 ≤25、每天 ≤24）：A 1318 笔 PF 0.85（−110R）；B 1189 笔 PF 0.74（−179R）；C 1227 笔 PF 0.76（−164R）；**D 888 笔，WR 48.2%，−53R，PF 0.89，剔除最佳单日 −74R** — 选入 paper（字面上「BTC 下跌」，且在真实限额下亏损最少；各变体差异不大，优势未获证明）。
BTC 急跌日（日收盘/开盘 ≤ −3%，11 天）：模型表现最差 — 变体 D 在限额下 246 笔，PF 0.78，−29R（无限额时 A/B/C/D 的 PF 为 0.40–0.45）。按状态：DOWNTREND PF ≈ 1.01（573 笔，变体 D，限额），TRANSITION PF ≈ 0.71（315 笔）。结果总体为负：模型以 paper 形式启用是为了收集前瞻数据，而不是作为可用的信号。
**回测局限：**宇宙 = 当前合约列表（幸存者偏差），2 个月且以熊市为主，交易按天高度相关（同一小时有大量币种），未计入 funding。
- `scanner.py`：状态为 `runner`（剩余部分移动止损）的币种现在固定在扫描范围内，以便 runner 按后续 K线 继续核算，直到日志出场。

## live 信号的新风险方案（2026-12-11）
取代起步期 1%、权益阶梯 2/2.5/3% 和 OI 提前 2%（代码保留，但当 `risk_stages.enabled` 时不再应用 `risk_ramp`，且 `equity_tiers.enabled` 与 `early_full_risk.enabled` = false）。
- 设置 `risk_stages = {enabled: true, stage1_risk_pct: 2.0, stage1_a_risk_pct: 3.0, stage2_risk_pct: 4.0, stage2_a_risk_pct: 5.0, stage2_min_trades: 10, drawdown_step_down_pct: 15, drawdown_fallback_risk_pct: 1.0, stage1_cap_pct: 3.0, stage2_cap_pct: 5.0, peak_lookback_days: 30, protection_scaled: true, ...}`。
- **阶段 1：**每笔 2%，评级 A — 3%。**阶段 2：**当自 2026-12-10 起计入 ≥ 10 笔真实交易（与起步期同一计数器；BingX 手动交易计入）且自该日起净实现结果为正 — 4%，评级 A — 5%。净结果 = 来自 BingX 收入历史的 REALIZED_PNL + 手续费 + funding（GET），在内存中计算；若 ≤ 0 或不可用 — 停留在阶段 1。
- **回撤 ≥ 峰值的 15%**（峰值在内存中从收入历史恢复，同前）：阶段 2 → 阶段 1；阶段 1 → 每笔 1%（A 也一样）。峰值未知时，不降级。
- **每笔交易上限**，含连胜加成：阶段 1 为 3%，阶段 2 为 5%。低优先级模型和「TRANSITION 中的 B-空单(SHORT)」例外 — 仍 ≤ 1%。杠杆：A ≤ 10×，其余 ≤ 5×。
- 风险不再取决于模型权重（权重保留用于统计/排序）。信号中：「余额 $X → 含费风险 $Y (Z%) … 保证金 N× $M」、「杠杆 N× … 保证金 $M」，以及一行「风险阶段 1: 每笔 2%, 评级 A 3% (上限 3%)」。
- **当日风控保护按新风险缩放**（`protection_scaled`）：阶段 1 — −2% 时风险 ×0.5，−4% 时停止新信号（≈2 个 2% 止损），硬限额 −6%；阶段 2 — −4% / −8%（≈2 个 4% 止损）/ −10%；降到 1% 档时 — 恢复 −2% / −3% / −6.7%。金字塔加仓的「不加仓」阈值跟随降险阈值。临时关闭 `protection.disabled_until`（2026-12-12T00:00:00Z）照旧有效。
- 风险阶段、峰值、权益和净结果不写入 state/公开文件/日志。

## PUMP_FADE_SHORT_15M_1H 转为 live（低优先级），2026-12-12
- 按所有者决定，模型从 `paper_only_models` 移除并加入 `active_models`、`low_priority_models`（上限 1.0%）和 `risk_ramp.exempt_low_priority_models` — 与 ROLLING_VWAP_REV_SHORT_15M 和 WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER 相同。
- 风险：任何阶段（阶段 1/2、连胜加成、风控保护）**不超过 1%** — 而不是主模型的 2–3% / 4–5%。杠杆：即使评级 A 也**不超过 5×**（低优先级 live 模型的新通用规则：`low_priority_max_leverage` = 5；以前评级 A 可得 10×）。
- 适用所有 live 过滤：BTC 4H 状态（空单(SHORT) 仅在 UNKNOWN 被拦截）、每日 4 个信号限额、低优先级模型每天最多 2 个名额、评级规则（含 TRANSITION 中 B-空单(SHORT) 例外）、BTC 冲击、最小止损 2%、ATR 过滤、partial_trail 出场、限价入场、当日风控保护 `protection_scaled`。
- 「转正提醒」只考察 paper 模型（`paper_only_models`，排除 `active_models`），因此对 PUMP_FADE 不再触发。模型既往的纸面记录保留在日志中；其他 paper 模型的核算未变。

## workflow 超时（2026-12-12）
`.github/workflows/skan.yml` 中 `scan` job 的 `timeout-minutes` 从 12 提高到 20：扫描耗时约 11–13 分钟，12 分钟限额下会被中断。

## PUMP_FADE 免于自适应权重暂停（2026-12-12）
`weighting.adaptive_pause_exempt_models`（默认 `["PUMP_FADE_SHORT_15M_1H"]`）— 列表中的模型不会因滚动 PF 进入自适应权重暂停。PUMP_FADE 保持低优先级风险 ≤ 1% 和杠杆 ≤ 5×。

## ROLLING_VWAP_REV_SHORT_15M — 风险 0.5%（2026-12-12）
`low_priority_models` 中的权重从 1.0 降为 0.5：信号风险 0.5%，消息中显示「权重 0.5% 风险」。

## 风控保护只按扫描器信号（2026-12-13）
手动交易不参与当日风控保护，也不会降低风险阶段。只统计与已发送信号匹配的已平仓交易（币种 + 方向 + 信号后的开仓窗口：15m → 60 分钟，1h → 3 小时，4h → 12 小时）。设置：`protection.signal_only`。

## RESEARCH_PAPERS — 研究机器人的三个纸面模型（2026-12-13）
仅纸面：不发 Telegram，不参与评级/风险/风控保护/名额，不在 `active_models` 也不在 `paper_only_models`（主纸面日志和 PROFIT_REVIEW 看不到它们）。自有日志 `research_paper_log.json` + 摘要 `research_paper_latest.json`（`state` 分支，仅公开市场数据和计数器）。模块 `research_papers.py`，设置 `settings.json` 中的 `research_papers`（总开关 `enabled` 以及每个模型的独立 `enabled`），测试 `tests/test_research_papers.py`。与研究工作区代码（`/workspace/strategy-research`）对账：15,400 个 bar×币种对 — 0 信号差异，1,879 笔入场 — 0「按收盘」出场差异。
- **VWAP_RANGE_MR_SENS_1H_PAPER**（`highwr.vwap_range`，z=1.0，ER<0.1，VWAP12）：VWAP12 按 (H+L+C)/3，权重 ≈ 成交量×典型价（Binance 报价成交量的代理）；dev=(close/VWAP12−1)/σ_日；ER72=|ln(C/C₋₇₂)|/Σ|72 根 1h 对数收益|。ER72<0.1 时：dev<−1 做多，dev>+1 做空，按 1h K线收盘入场。TP = 入场时的 VWAP，SL = 到 VWAP 距离的另一侧 1.5 倍，最长 48 小时。
- **MT_M1TREND_D1DIP_1D_PAPER**（`batch100 f101`，k=10，H=96）：每天按 23:00 UTC 收盘 K线决策一次。LONG：720 小时收益率 > 0 且日 RSI(2) < 10；SHORT：< 0 且 RSI(2) > 90（Wilder RSI，日收盘 ewm α=1/2，当天需有 ≥18/24 根K线有效）。96 小时后或更早按 3σ_日 反向止损出场（研究中按小时收盘；此处提供日内逐bar变体 + 「按收盘」变体 = 与研究一致）。
- **C9S2_RETAIL_VS_TREND_1H_PAPER**（`cycle9_s2.retail_vs_trend`，L=720，lz=1.0，pz=0，TP=SL=1.5σ_日，72 小时）：上升趋势 = close>SMA720 且 close>close₋₇₂₀（下降镜像），回调：24h 收益率 z<0（LONG）/ >0（SHORT）— 这个 pz=0 条件存在于研究代码中；z = 30 天 z-score ln(Binance USDT-M 全局账户多空比, 1h)（窗口 720，最少 360）。z<−1 做多，z>+1 做空，仅在信号出现的当下入场。LONG/SHORT 统计分列（研究中多单不在样本内且偏弱）。
- **σ_日** = std(1h pct_change, 窗口 720, 最少 360)×√24 — 与研究代码完全一致（算术而非对数收益率：差异可忽略）。
- **宇宙** — 扫描器币种（核心 + 轮动 + 固定）∪ 回测的 11 个币（BTC ETH SOL BNB XRP DOGE ADA AVAX LINK LTC SUI）；每条记录有 `in_core11`，摘要中分列「在 11 内」和「11 之外」。
- **核算**：日内按 high/low（止损优先；跳空越过止损 — 按 open），「close-only」— 同样入场按收盘出场（与研究一致）。每边成本：A 0.07%，B 0.12%（与研究一致）；R = 净结果 / 到止损距离。按信号 K线收盘（收盘价）入场，日志记录 `registered_at_ms` 和 `late_bars`。
- **数据**：BingX 1h K线（不是研究中的 Binance）— 取自扫描器已下载的市场数据；缺失的历史（≥760 根K线）每次运行最多补 30 个币（`research_bars_1h.json`，每币约 800 根K线）。多空比缓存（`research_lsr_cache.json`）— Binance 公开 `/futures/data/globalLongShortAccountRatio`（1h，约保存 30 天）。若 Binance 不可达（例如从 GitHub 服务器返回 HTTP 451），c9s2 跳过入场并将原因 `LSR_HTTP_451` 写入 `skips` 计数器（日志行 `research_papers skips:`）；日 RSI 和 VWAP 模型不依赖 Binance。
- **日志**：行 `research_papers: status=… entries=… open=… lsr_requests=… lsr_blocked=…` 和 `research_papers skips: {…}`。

## VWAP_RANGE_REV_1H — 转为 live（2026-12-14，按所有者决定）
现有模型 `VWAP_RANGE_REV_1H`（不是 `VWAP_RANGE_MR_SENS_1H_PAPER`）从 `paper_only_models` 转入 `active_models`，并按 `ROLLING_VWAP_REV_SHORT_15M` 的方式配置：`low_priority_models.VWAP_RANGE_REV_1H = 0.5`（风险 0.5%）、杠杆 ≤ 5×（`low_priority_max_leverage`）、限价入场（`limit_entry`）、起步期豁免（`risk_ramp.exempt_low_priority_models`）。适用常规 live 规则：评级 A（`only_a_signals`）、日限额与 `low_priority_max_per_day`、BTC 状态与 BTC 冲击、止损 ≥ 2%（`min_stop_pct`）、ATR、风控保护只按信号。止盈 — 自有（入场时 VWAP，`fixed_take`），按时间出场 48 根 1h K线。「转正提醒」对它不再触发（只看 `paper_only_models`）。纸面日志 `paper_log.json` 未变。测试：`tests/test_vwap_range_rev_live.py`。
