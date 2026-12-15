"""公开版的Telegram层：仅限选定的型号， 过滤、持仓规模、涨停板。

仅 信号 （半直播）。该模块不包含下订单代码，也不使用交换密钥。
决定是根据纸质期刊中已记录的内容做出的 信号:
  1.模型必须在active_models列表中（settings.json或ACTIVE_MODELS）；
  2. BTC 4H模式（market_regime_v4通过market_regime_gate）： 空单(SHORT) 跳过未知（TRANSITION for 空单(SHORT) 从 2026 年 12 月 11 日起允许），
     多单(LONG) — 过渡/未知/下降趋势（自己看涨 过滤 多单(LONG)-模型 bull_long_regime 保留）；
  3. 信号 跳过如果 止损 min_stop_pct % 更接近价格 信号;
  4. 规模：风险$=本金* 风险％ ;交易量 = 风险$ / (止损% + 成本%);
  5. 白天 止损：如果已实现的纸质结果已发送 信号 为了
     当日 (UTC) <= -daily_loss_limit_pct % 本金, 新 信号 未发送
     直到第二天 UTC（通知到达一次）；加上每日最大信号数限制。
跳过的原因写在 public_signals_latest.json 和 state.json (public_signals.skip_log) 中。
"""
import json
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from market_regime_gate import _asof_4h
import cvd_flow
import deriv_data
import exit_sim
import filters4h
import momentum_ls
import bingx_account
import portfolio
import promotion_alert
from public_stats import (bump, reason_key, build_daily, build_summary, write_stats, daily_text, pf_stats)

DAY_MS = 86_400_000
DEFAULTS = {
    # 实时模型（可在 Telegram 上找到）：三个主要模型 + 两个减轻重量的模型
    'active_models': ['OI_PRICE_EXPANSION_PROXY_SHORT_1H', 'MTF_LAB_WEEKLY_FLIP_SHORT_1H',
                      'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H',
                      'ROLLING_VWAP_REV_SHORT_15M', 'WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER',
                      'PUMP_FADE_SHORT_15M_1H', 'VWAP_RANGE_REV_1H'],
    # 仅纸质会计和每周总结；不会发送到 Telegram，老虎机和每日限额不会被消耗
    'paper_only_models': ['VP_SUPPORT_LONG_1H', 'OVERSOLD_HL_BREAK_LONG_1H', 'CVD_DIVERGENCE_REV_1H',
                          'BREAKOUT_OI_VOL_4H', 'OI_PRICE_EXPANSION_REAL_OI_SHORT_1H', 'OI_PRICE_EXPANSION_REAL_OI_LONG_1H',
                          'NEWS_IMPULSE_15M', 'LIQ_CONTINUATION_15M', 'LIQ_REVERSAL_15M',
                          'RS_LONG_VS_BTC_DOWN_1H'],
    # 具有硬风险上限和低风险的实时模型 优先 （原来的三个总是排在第一位）
    'low_priority_models': {'ROLLING_VWAP_REV_SHORT_15M': 0.5, 'WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER': 1.0,
                            'PUMP_FADE_SHORT_15M_1H': 1.0, 'VWAP_RANGE_REV_1H': 0.5},
    'low_priority_max_leverage': 5,      # 杠杆 低优先级实时模型不高于 5×
    'low_priority_max_per_day': 2,       # 从 max_signals_per_day 开始，他们可用的插槽数量不超过这些
    # 促销文件 -> 手动实时（通过编辑设置）：n >= Promotion_min_trades 且 PF > Promotion_min_pf
    'promote_min_trades': 15,
    'promote_min_pf': 1.0,
    # 评级 信号 A/B/C：积分0..9（模型+PF最多4，BTC模式最多2，RR最多1，交易量最多1， 止损 最多 1)
    'grading': {'enabled': True, 'a_min': 6.5, 'b_min': 4.5},
    'only_a_signals': True,              # true：仅电报评级A、B 保留为 C（纸质记录）
    # BTC震荡：跌势受阻 多单(LONG) 根据 alts，高度 - 空单(SHORT) （实时；仅纸质版仅标记）
    'btc_shock': {'enabled': True, 'h1_pct': 1.5, 'h4_pct': 3.0},
    # 过滤 波动性：ATR14 占 TF 模型价格的百分比
    'atr_filter': {'enabled': True, 'bounds_pct': {'15m': [0.25, 2.5], '1h': [0.5, 5.0], '4h': [1.0, 10.0]}},
    # 出场 按时间：N内 K线 TF 模型持仓已平仓（原因“time_exit”）
    'time_exit': {'enabled': True, 'bars': {'15m': 48, '1h': 24, '4h': 12},
                  'bars_by_model': {'NEWS_IMPULSE_15M': 8, 'LIQ_CONTINUATION_15M': 8, 'LIQ_REVERSAL_15M': 8,
                                'VWAP_RANGE_REV_1H': 48}},
    # CVD代理（仅限纸质/注释）：taker-buy klines Binance； 信号 不阻塞
    'cvd': {'enabled': True, 'window_hours': 12, 'min_price_move_pct': 0.3, 'min_slope': 0.03,
            'max_fetches_per_run': 40, 'time_budget_s': 60, 'timeout_s': 8, 'bars': 200, 'scan_symbols_max': 12,
            'short_flow': True, 'short_minutes': 60, 'agg_max_requests': 24, 'agg_max_pages': 6, 'agg_time_budget_s': 40},
    # 起步期 风险：目前已关闭直播-信号 < trades_threshold — 风险和权重 × 因子（最大 1%），然后满（2%）
    'risk_ramp': {'enabled': True, 'trades_threshold': 10, 'factor': 0.5, 'force_stage': None, 'offset': 0, 'exempt_low_priority_models': ['ROLLING_VWAP_REV_SHORT_15M', 'WEAK_BREAKDOWN_VOLUME_GUARD_SHORT_4H_PAPER',
                                                        'PUMP_FADE_SHORT_15M_1H', 'VWAP_RANGE_REV_1H']},
    # 对 BingX 帐户的只读访问权限（秘密 BINGX_API_KEY / BINGX_SECRET_KEY）： 权益 对于尺寸，真实
    # 已关闭交易 起步期 风险、每日盈亏限额、持仓传递代币。账户详情
    # 不会在任何地方保存或记录（仅在发送给所有者的 Telegram 消息中）。
    'account': {'enabled': True, 'count_trades_since': '2026-12-10', 'use_equity': True, 'use_positions_filter': True,
                'use_daily_pnl': True, 'notify_unavailable': True, 'timeout_s': 10, 'max_calls': 40,
                # 投资组合：未平仓头寸+真实交易，挂钩 信号 （仅电报，状态/日志中没有任何内容）
                'portfolio': True, 'notify_close': True, 'portfolio_lookback_days': 7, 'match_window_hours': 2,
                'match_price_tol_pct': 1.0, 'close_notice_window_hours': 3},
    # funding-过滤 （只有每个项目的资金/资金通行证注释 信号;仅当enforce_live时块才有效）
    'funding_filter': {'enabled': True, 'enforce_live': False, 'long_max_pct8h': 0.05, 'short_min_pct8h': 0.0,
                       'long_max_annualized_pct': None},
    # 纸质模型的公共 OI/资助（OI_PRICE_EXPANSION_REAL_OI_*、BREAKOUT_OI_VOL_4H）
    'deriv': {'enabled': True, 'oi_symbols': ['BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'DOGE', 'ADA', 'AVAX', 'LINK', 'LTC', 'DOT', 'TRX'],
              'pace_s': 1.0, 'keep_hours': 40, 'oi_min_change_pct': 1.0, 'breakout_donchian': 20,
              'breakout_vol_ratio': 1.5, 'breakout_min_oi_change_pct': 2.0, 'breakout_oi_lookback_bars': [1, 2, 3]},
    # 纸 多单(LONG)/空单(SHORT)- 横截面动量投资组合（从不上Telegram，不占用位置）
    'momentum_ls': {'enabled': True, 'rebalance_days': 5, 'universe_size': 1000, 'min_quote_volume_usd': 300000,
                    'lookbacks_days': [14, 28, 56], 'skip_days': 1, 'n_long': 5, 'n_short': 5, 'fee_pct': 0.05,
                    'start_equity': 100.0, 'pace_s': 0.1, 'workers': 4, 'time_budget_s': 150, 'curve_keep_days': 120},
    # 风控保护 一天内 (UTC)：PnL 天 <= -reduce_at_pct -> 其他人的风险 信号 x reduce_factor;
    # <= -stop_at_pct -> 新 信号 直到第二天； daily_loss_limit_pct 硬限制仍保留为储备金
    'protection': {'enabled': True, 'reduce_at_pct': 2.0, 'reduce_factor': 0.5, 'stop_at_pct': 3.0,
                   # 暂时关闭所有 止损 对于每日损失（−2% ×0.5，−3% 暂停，硬−6.7%），直到指定时间 UTC；
                   # 在他之后 风控保护 自行开启。 null/'' - 不禁用。
                   'disabled_until': '2026-12-12T00:00:00Z',
                   # 风控保护 并降级为 回撤 仅考虑已发送物品的交易 信号 扫描仪；
                   # 不考虑用户的手动交易（启用= false - 之前的行为：整个盈亏账户）
                   'signal_only': {'enabled': True, 'lead_min': 5, 'extra_bars': 1, 'min_window_min': 60, 'max_window_hours': 12}},
    'majors_only': {'manual': False, 'auto': True, 'symbols': ['BTC-USDT', 'ETH-USDT', 'SOL-USDT'],
                    'auto_on_shock': True, 'auto_on_protection': True},
    'ranking': {'enabled': True, 'min_trades': 10, 'disable_pf': 0.9, 'disable_min_trades': 15, 'boost_pf': 1.3},
    'liquidations': {'enabled': True, 'models': True, 'window_min': 15, 'max_per_day': 2, 'cooldown_hours': 1,
                     'symbols': ['BTC', 'ETH', 'SOL', 'XRP', 'DOGE', 'BNB', 'LINK', 'AVAX'], 'dominance': 0.6, 'model_dominance': 0.65,
                     'thresholds_usd': {'BTC': 2000000, 'ETH': 1500000, 'SOL': 800000}, 'default_threshold_usd': 400000,
                     'total_threshold_usd': 4000000, 'oi_drop_pct': 1.5, 'oi_price_pct': 1.0},
    'news_impulse': {'enabled': True, 'majors_pct': 2.0, 'alts_pct': 4.0, 'atr_mult': 2.0, 'min_abs_pct': 1.5, 'vol_ratio': 3.0,
                     'min_retrace': 0.38, 'max_retrace': 0.50, 'max_pullback_bars': 4, 'stop_mode': 'low', 'rr': 2.0,
                     'oi_required_if_available': True, 'min_stop_pct': 0.3, 'max_stop_pct': 20.0},
    'review': {'enabled': True, 'min_loss_r': 0.3},
    # 模式 出场: 'partial_be' (实时默认值: 50% at +1R, 止损在 保本)| “金字塔”（仅 评级 A) | 'plain'
    'exit_mode': 'partial_be',
    'partial_be': {'fraction': 0.5, 'trigger_r': 1.0},
    'pyramiding': {'add_risk_fraction': 0.5, 'max_adds': 2, 'fit_to_cap': True, 'min_add_fraction': 0.05,
                   'max_total_risk_pct': {'full': 2.5, 'ramp': 1.25}, 'no_adds_day_pct': 2.0},
    'vwap_range': {'enabled': True, 'vwap_bars': 12, 'sigma_mult': 1.0, 'er_bars': 72, 'er_max': 0.10, 'stop_mult': 1.5,
                   'min_quote_volume_usd': 300000, 'max_symbols': 400, 'workers': 6, 'pace_s': 0.05, 'time_budget_s': 60,
                   'live_min_stop_pct': 2.0, 'min_stop_pct': 0.05, 'max_stop_pct': 25.0},
    # 监控 BingX 未平仓头寸（仅限 GET；仅在 Telegram 中发出警报，请参阅position_watch.py）
    # 纸模型的“晋升候选”警报（仅通知；不会自动更改任何内容）
    'promotion_alert': {'enabled': True, 'min_trades': 20, 'min_pf': 1.3, 'min_total_r': 0.0, 'min_r_without_best_day': 0.0,
                        'max_alerts_per_model': 5},
    'position_watch': {'enabled': True, 'alert_no_stop': True, 'max_leverage': 10.0, 'r_multiple': 1.0, 'liq_proximity': 0.3,
                       'max_alerts_per_day': 6, 'min_age_min': 3, 'price_timeout_calls': 8,
                       # 金字塔提示：位置 ≥ +1R 且止损在 保本或进一步→“可以添加”，总风险≤初始风险
                       'pyramid_hint': True, 'max_add_fraction': 1.0,
                       # 尾随提示止损 +1R后：最佳价格∓ Trailing_runner.atr_mult×ATR(trail_frame)，步长≥alert_step_r
                       'trail_hint': True, 'trail_frame': '1h'},
    # RS_LONG_VS_BTC_DOWN_1H：仅限纸质文件（参见 rs_long_vs_btc.py）；块 多单(LONG) 按模式 BTC 不会改变 - 仅模式/冲击假设注释
    'rs_long': {'enabled': True, 'regimes': ['DOWNTREND', 'TRANSITION'], 'ret_hours': 12, 'min_outperf_pct': 3.0,
                'min_coin_ret_pct': 0.0, 'btc_ret_max_pct': -0.5, 'vol_bars': 24, 'min_vol_ratio': 1.0, 'ema_bars': 20,
                'structure': False, 'break_bars': 12, 'min_stop_pct': 2.0, 'atr_mult': 1.5, 'max_stop_pct': 10.0,
                'min_quote_volume_usd': 50000, 'max_symbols': 600, 'workers': 6, 'pace_s': 0.05, 'time_budget_s': 70,
                'max_new_per_run': 3, 'max_open': 25, 'max_per_day': 24},
    # RESEARCH_PAPERS：研究机器人的三个论文模型（research_papers.py）。唯一的论文：您的期刊research_paper_log.json，
    # 不要进入 Telegram、等级、风险和 风控保护。每个模型都使用单独的启用标志来启用。
    'research_papers': {'enabled': True,
                        'core11': ['BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'DOGE', 'ADA', 'AVAX', 'LINK', 'LTC', 'SUI'],
                        'cache_bars': 800, 'bootstrap_bars': 1000, 'bootstrap_per_run': 30, 'workers': 3, 'pace_s': 0.15,
                        'time_budget_s': 90, 'max_catchup_bars': 3, 'cost_a_each_side': 0.0007, 'cost_b_each_side': 0.0012,
                        'vwap_range_mr_sens': {'enabled': True, 'vwap_bars': 12, 'z': 1.0, 'er_bars': 72, 'er_max': 0.1,
                                               'sl_mult': 1.5, 'max_hold_bars': 48},
                        'mt_m1trend_d1dip': {'enabled': True, 'ret_bars': 720, 'rsi_k': 10, 'hold_bars': 96, 'sl_sigma': 3.0,
                                             'min_daily_chain': 20},
                        'c9s2_retail_vs_trend': {'enabled': True, 'lookback': 720, 'lz': 1.0, 'pz': 0.0, 'tp_sigma': 1.5,
                                                 'sl_sigma': 1.5, 'max_hold_bars': 72, 'lsr_hosts': ['https://fapi.binance.com'],
                                                 'lsr_max_age_h': 1, 'lsr_warm_per_run': 12, 'lsr_budget_s': 60,
                                                 'lsr_keep': 760, 'lsr_pace_s': 0.1}},
    # 风险等级从 权益 BingX（之后 起步期): <100$ → 2%, 100–150$ → 2.5%, >150$ → 3%; 回撤 ≥峰值的 15% → 降低一级。
    # 峰值从 BingX 收益历史记录 (GET) 恢复到内存中，并且不保存在任何地方；没有历史→底部步骤。
    'equity_tiers': {'enabled': False, 'bounds_usd': [100.0, 150.0], 'risk_pct': [2.0, 2.5, 3.0], 'drawdown_step_down_pct': 15.0,
                     'hard_cap_pct': 3.0, 'peak_lookback_days': 30},
    # 早期完全风险：A-信号 这些模型在统计交易的 min_ramp_trades 之后接收risk_pct 起步期
    'early_full_risk': {'enabled': False, 'models': ['OI_PRICE_EXPANSION_PROXY_SHORT_1H'], 'grades': ['A'], 'min_ramp_trades': 5,
                        'risk_pct': 2.0},
    # 部分固定在 +1R 后余数的尾随：无 出场 按时间， 止损 = 最佳价格 ∓ atr_mult×ATR(atr_period)
    'trailing_runner': {'enabled': True, 'atr_mult': 2.0, 'atr_period': 14, 'max_runner_bars': {'15m': 192, '1h': 96, '4h': 48},
                        'keep_take': False, 'alert_step_r': 0.5},
    # 仅限制帖子 入场 略好于市场：offset = atr_frac×ATR [min_offset_pct;内] max_offset_pct] 价格的%
    'limit_entry': {'enabled': True, 'atr_frac': 0.1, 'min_offset_pct': 0.05, 'max_offset_pct': 0.1, 'maker_fee_pct': 0.02,
                    'valid_bars': 2},
    # 新风险计划上线-信号（2026 年 11 月 12 日）：第 1 阶段 - 2% 权益 为了达成协议 评级 A-3%；第 2 阶段 - 计算时
    # ≥ 2026-12-10 以来实际交易的 stage2_min_trades 且其净实现结果 > 0: 4% / A 5%。 回撤 ≥峰值的15% —
    # 降低一级（从第 1 阶段 → 1%）。每笔交易上限（包括系列奖金）：第 1 阶段 3%，第 2 阶段 5%。替换 起步期 1%,
    # Equity_tiers 和 Early_full_risk（它们保留在代码中，但被禁用）。纯盈亏和峰值仅存在于记忆中。
    'risk_stages': {'enabled': True, 'stage1_risk_pct': 2.0, 'stage1_a_risk_pct': 3.0, 'stage2_risk_pct': 4.0, 'stage2_a_risk_pct': 5.0,
                    'stage2_min_trades': 10, 'drawdown_step_down_pct': 15.0, 'drawdown_fallback_risk_pct': 1.0,
                    'stage1_cap_pct': 3.0, 'stage2_cap_pct': 5.0, 'peak_lookback_days': 30,
                    # 白天 风控保护 阶段风险量表： ≈1 后风险降低 止损 基本风险，在 ≈2 后停止 止损
                    'protection_scaled': True,
                    'protection_stage1': {'reduce_at_pct': 2.0, 'stop_at_pct': 4.0, 'halt_at_pct': 6.0},
                    'protection_stage2': {'reduce_at_pct': 4.0, 'stop_at_pct': 8.0, 'halt_at_pct': 10.0},
                    'protection_fallback': {'reduce_at_pct': 2.0, 'stop_at_pct': 3.0, 'halt_at_pct': 6.7}},
    # only_a_signals 的异常：SHORT 评级 B 在 BTC 4H 模式下，实时数据是从风险较低 (≤risk_cap_pct) 的制度发送的，并且 杠杆 ≤ max_leverage
    'b_short_transition': {'enabled': True, 'regimes': ['TRANSITION'], 'risk_cap_pct': 1.0, 'max_leverage': 5},
    'pump_fade': {'enabled': True, 'pump_min_pct': 15.0, 'pump_min_hours': 2, 'pump_max_hours': 8, 'min_quote_volume_usd': 300000,
                  'max_deep_checks': 70, 'workers': 4, 'pace_s': 0.05, 'time_budget_s': 45,
                  'wick_frac': 0.5, 'level_tol_pct': 1.0, 'vol_decline_ratio': 0.75, 'min_signs': 2, 'vol_recent_bars': 3,
                  'stop_buffer_pct': 0.3, 'min_stop_pct': 2.0, 'max_stop_pct': 20.0,
                  'atr_tag_pct': 4.0, 'new_listing_days': 60, 'age_recheck_hours': 24},
    'promotion': {'enabled': True, 'mode': 'suggest', 'min_pf': 1.3, 'min_trades': 25, 'near_min_trades': 15,
                  'min_days': 14, 'wr_warn': 45.0, 'weight_pct': 1.0},
    'streak_boost': {'enabled': True, 'wins': 3, 'factor': 1.5, 'max_risk_pct': 2.5, 'neutral_abs_r': 0.1, 'lookback': 30},
    'time_exit_alert': True,
    'filters4h': {'rsi_long_max': 75, 'rsi_short_min': 25, 'st_period': 10, 'st_mult': 3.0},
    'daily_report_telegram': True,       # UTC 00:00 后首次发布的一个简短摘要（仅限 Telegram）
    'report_every_days': 1,              # 1 = 每天，2 = 每两天
    'stats_keep_days': 90,
    'deposit_usd': 80.0,
    'risk_pct': 2.0,                 # 每笔交易的最大风险，% 本金
    'cost_pct': 0.2,                     # 如果 Fees.enabled=false 则回退：总成本（圆圈）占头寸的百分比
    # 头寸金额的佣金：亏损 止损 包括佣金（入场+出场 通过 止盈 率）和滑点 = 目标风险
    'fees': {'enabled': True, 'taker_fee_pct': 0.05, 'slippage_pct': 0.05},   # 吃单者 BingX 每方 0.05%； slippage_pct — 每边的边距
    'leverages_shown': [5],
    'leverage': {'max_by_grade': {'A': 10, 'B': 5, 'C': 5}, 'steps': [10, 8, 6, 5, 4, 3, 2, 1], 'maint_margin_rate': 0.005,
                 'mmr_by_symbol': {}, 'liq_buffer_pct': 1.5},
    'max_leverage': 5,
    'min_capped_risk_fraction': 0.5,  # 当有限时 杠杆：如果实际风险<计划的50% - 信号 跳过
    'min_stop_pct': 2.0,
    'block_btc_4h_regimes_short': ['UNKNOWN'],
    'block_btc_4h_regimes_long': ['TRANSITION', 'UNKNOWN', 'DOWNTREND'],
    'daily_loss_limit_pct': 6.7,
    'max_signals_per_day': 4,
    # 自适应模型权重（每笔交易的风险取决于卷纸结果）。
    'weighting': {
        'enabled': True,
        'window_trades': 20,          # 滑动窗口：模型的最后 N 个已关闭的纸质交易
        'fallback_days': 14,          # 如果关闭的交易少于 N 笔，则取最近 D 天的交易
        'min_trades': 10,             # 小于此值是默认风险 (default_risk_pct)
        'priority_risk_pct': 2.0,     # 平均 R 的最佳模型 (n >= min_trades, avg R > 0)
        'positive_risk_pct': 1.5,     # 其他平均 R > 0
        'nonpositive_risk_pct': 1.0,  # avg R <= 0
        'pause_min_trades': 15,       # 如果 n >= this 且 PF <pause_pf 则暂停
        'pause_pf': 0.8,
        'unpause_pf': 1.0,            # 当滑动 PF >= this 时删除暂停
        'adaptive_pause_exempt_models': ['PUMP_FADE_SHORT_15M_1H'],   # 这些模型不会因自适应权重而暂停（保持其风险/上限）
        'default_risk_pct': {'BULL_TREND_V1_SWEEP_REVERSAL_LONG_1H': 1.5},
        'default_risk_pct_other': 2.0,
        'weekly_summary': True,
    },
}
NESTED = ('account', 'risk_ramp', 'cvd', 'weighting', 'grading', 'btc_shock', 'atr_filter', 'time_exit', 'funding_filter', 'deriv', 'momentum_ls', 'protection', 'filters4h', 'majors_only', 'ranking', 'liquidations', 'news_impulse', 'review', 'leverage', 'partial_be', 'pyramiding', 'streak_boost', 'promotion', 'pump_fade', 'vwap_range', 'b_short_transition', 'position_watch', 'promotion_alert', 'equity_tiers', 'early_full_risk', 'trailing_runner', 'limit_entry', 'rs_long', 'risk_stages', 'research_papers')


def _deep(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = _deep(out[k], v) if isinstance(out.get(k), dict) and isinstance(v, dict) else v
    return out


ENV_FLOAT = {'DEPOSIT_USD': 'deposit_usd', 'RISK_PCT': 'risk_pct', 'COST_PCT': 'cost_pct',
             'MIN_STOP_PCT': 'min_stop_pct', 'DAILY_LOSS_LIMIT_PCT': 'daily_loss_limit_pct'}


def load_settings(root=None):
    s = dict(DEFAULTS)
    path = Path(root or Path(__file__).resolve().parent) / 'settings.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        s.update({k: v for k, v in data.items() if k in DEFAULTS and k not in NESTED})
        for k in NESTED:
            if isinstance(data.get(k), dict):
                s[k] = _deep(DEFAULTS[k], data[k])
    except (OSError, ValueError):
        pass
    for k in NESTED:
        s[k] = _deep(DEFAULTS[k], s[k])
    if os.getenv('WEIGHTING_ENABLED', '').strip() in ('0', 'false', 'False'):
        s['weighting']['enabled'] = False
    if os.getenv('ONLY_A_SIGNALS', '').strip() in ('1', 'true', 'True'):
        s['only_a_signals'] = True
    elif os.getenv('ONLY_A_SIGNALS', '').strip() in ('0', 'false', 'False'):
        s['only_a_signals'] = False
    for env, key in ENV_FLOAT.items():
        raw = os.getenv(env, '').strip()
        if raw:
            try:
                s[key] = float(raw)
            except ValueError:
                pass
    raw = os.getenv('MAX_SIGNALS_PER_DAY', '').strip()
    if raw.isdigit():
        s['max_signals_per_day'] = int(raw)
    raw = os.getenv('ACTIVE_MODELS', '').strip()
    if raw:
        s['active_models'] = [x.strip() for x in raw.split(',') if x.strip()]
    return s


def active_models(root=None):
    """扫描仪在纸质日志中注册的所有模型：实时 + 仅纸质。"""
    s = load_settings(root)
    return frozenset(s['active_models']) | frozenset(s.get('paper_only_models', []))


def live_models(root=None):
    return frozenset(load_settings(root)['active_models'])


def contract_map(payload):
    """{'BTC': {'min_qty':..,'min_usdt':..,'qty_precision':..}}来自答案/quote/contracts。"""
    out = {}
    data = payload.get('data') if isinstance(payload, dict) else None
    if isinstance(data, dict):
        data = data.get('contracts', data.get('list', []))
    for row in data or []:
        try:
            symbol = row['symbol']
            if not symbol.endswith('-USDT'):
                continue
            out[symbol[:-5]] = {
                'min_qty': float(row.get('tradeMinQuantity') or 0),
                'min_usdt': float(row.get('tradeMinUSDT') or 0),
                'qty_precision': int(row.get('quantityPrecision') or 0)}
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return out


def fmt(x):
    return f'{x:.8g}'


def leverage_max(s, grade):
    """最大 杠杆 为了 评级 （默认A=10×，B/C=5×）；没有 评级 — 一般最大杠杆。"""
    m = (s.get('leverage') or {}).get('max_by_grade') or {}
    return float(m.get(grade, s['max_leverage'])) if grade else float(s['max_leverage'])


def mmr_for(symbol, contract, cfg):
    """支持率保证金：来自BingX合约数据（如果有），否则按符号设置，否则一般（0.5%）。"""
    for v in ((contract or {}).get('mmr'), (cfg.get('mmr_by_symbol') or {}).get(symbol), cfg.get('maint_margin_rate')):
        if isinstance(v, (int, float)) and 0 < v < 0.5:
            return float(v)
    return 0.005


def pick_leverage(stop_frac, max_lev, mmr, cfg):
    """最大的 杠杆 <= max_lev，此时距离 强平 （孤立的 保证金) >= 止损 + 缓冲区。
    强平 ≈ 入场 × (1 ∓ (1/L − mmr)). -> (杠杆，距离 强平 以分数形式递减）。"""
    buf = float(cfg.get('liq_buffer_pct', 1.5)) / 100
    steps = sorted({float(x) for x in cfg.get('steps') or [10, 8, 6, 5, 4, 3, 2, 1] if 0 < float(x) <= max_lev} | {float(max_lev)}, reverse=True)
    for lv in steps:
        dist = 1 / lv - mmr
        if dist >= stop_frac + buf:
            return lv, dist, steps.index(lv)
    lv = 1.0
    return lv, 1 / lv - mmr, len(steps)


def size_position(entry, stop, side, settings, contract=None):
    """仓位大小。返回字典；如果无法打开，则“跳过”键已满。"""
    if not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in (entry, stop)):
        return {'skip': 'BAD_PRICES'}
    stop_frac = abs(stop - entry) / entry
    if (side == 'SHORT' and stop <= entry) or (side == 'LONG' and stop >= entry):
        return {'skip': 'STOP_ON_WRONG_SIDE'}
    deposit, risk_pct = float(settings['deposit_usd']), float(settings['risk_pct'])
    fcfg = settings.get('fees') or DEFAULTS['fees']
    if fcfg.get('enabled', True):
        taker = float(fcfg.get('taker_fee_pct', 0.05)) / 100
        slip = float(fcfg.get('slippage_pct', 0.05)) / 100
        if settings.get('_maker_entry_pct') is not None:                       # 限制 入场: 制造商开启 入场,不打滑 入场
            fee_frac = float(settings['_maker_entry_pct']) / 100 + taker
            cost = fee_frac + slip
        else:
            fee_frac = 2 * taker                                                # 入场 + 出场 通过 止损 （体积 出场 ≈ 体积 入场)
            cost = fee_frac + 2 * slip
    else:
        fee_frac = None
        cost = float(settings['cost_pct']) / 100
    risk_usd = deposit * risk_pct / 100
    notional = risk_usd / (stop_frac + cost)
    needed_lev = notional / deposit
    lcfg = settings.get('leverage') or DEFAULTS['leverage']
    mmr = mmr_for(settings.get('_symbol'), contract, lcfg)
    lev, liq_dist, stepped = pick_leverage(stop_frac, float(settings['max_leverage']), mmr, lcfg)
    max_notional = deposit * lev
    capped = notional > max_notional
    if capped:                      # 位置限制为最大 杠杆 （实际风险会小于计划）
        notional = max_notional
    qty = notional / entry
    note = []
    if contract:
        prec = max(0, contract['qty_precision'])
        step = 10 ** -prec
        qty = math.floor(qty / step + 1e-9) * step
        notional = qty * entry
        min_notional = max(contract['min_qty'] * entry, contract['min_usdt'])
        if qty < contract['min_qty'] or notional < contract['min_usdt']:
            return {'skip': 'BELOW_BINGX_MIN', 'stop_pct': stop_frac * 100, 'risk_usd': risk_usd,
                    'notional': notional, 'min_notional': min_notional, 'min_qty': contract['min_qty']}
        note.append(f"BingX 最小下单量: {contract['min_qty']:g} 枚 / ${contract['min_usdt']:g} — 符合")
    else:
        note.append('BingX 最小下单量未校验（无合约数据）— 请在 App 内确认')
        qty = float(f'{qty:.4g}')
        notional = qty * entry
    real_risk = notional * (stop_frac + cost)
    price_risk = notional * stop_frac
    if capped and real_risk < float(settings.get('min_capped_risk_fraction', 0.5)) * risk_usd:
        return {'skip': 'NEEDS_OVER_MAX_LEVERAGE', 'notional': notional, 'needed_leverage': needed_lev,
                'stop_pct': stop_frac * 100, 'risk_usd': risk_usd}
    return {'skip': None, 'stop_pct': stop_frac * 100, 'risk_usd': risk_usd, 'real_risk_usd': real_risk,
            'real_risk_pct': real_risk / deposit * 100, 'capped': capped,
            'price_risk_usd': price_risk, 'cost_usd': real_risk - price_risk,
            'notional': notional, 'qty': qty, 'needed_leverage': needed_lev,
            'margins': {int(lev): notional / lev},
            'leverage': lev, 'lev_max': float(settings['max_leverage']), 'lev_stepped': stepped, 'mmr': mmr,
            'margin': notional / lev, 'liq_dist_pct': liq_dist * 100,
            'liq_price': entry * (1 - liq_dist) if side == 'LONG' else entry * (1 + liq_dist),
            'notes': note,
            'warn_leverage': [int(lev)] if notional / lev > deposit else []}


def btc_regime(market, signal_close_ms):
    try:
        return _asof_4h(market, 'BTC', signal_close_ms).get('regime', 'UNKNOWN')
    except Exception:
        return 'UNKNOWN'


ARROW = {'UP': '↑', 'DOWN': '↓', 'FLAT': '→'}


def flags_line(fl):
    """Telegram 注释行（简短）：4H 过滤与 CVD/资金费率/冲击。无数据时为空。"""
    if not fl:
        return []
    out = []
    l4 = filters4h.line(fl)
    if l4:
        out.append(l4)
    parts = []
    if fl.get('cvd4h_dir'):
        a = fl.get('cvd4h_agree')
        parts.append(f"CVD 4h {ARROW.get(fl['cvd4h_dir'], '')} " + {'AGREE': '一致', 'DISAGREE': '⚠️背离'}.get(a, ''))
    if fl.get('cvd1h_dir'):
        parts.append(f"CVD 1h {ARROW.get(fl['cvd1h_dir'], '')} " + {'AGREE': '✅', 'DISAGREE': '⚠️'}.get(fl.get('cvd1h_agree'), ''))
    if fl.get('funding_pct8h') is not None:
        parts.append(f"资金费率 {fl['funding_pct8h']:+.3f}% " + {'PASS': '✅', 'FAIL': '⚠️'}.get(fl.get('funding_pass'), ''))
    if fl.get('shock') and fl['shock'] != 'NONE':
        parts.append('BTC 异动 ⚠️')
    if parts:
        out.append(' · '.join(p.strip() for p in parts))
    return out


def leverage_line(sizing):
    """«杠杆 10×（逐仓）· 保证金 $M · 强平价 ≈ P»（杠杆下调时附说明）。"""
    line = (f"杠杆 {sizing['leverage']:g}×（逐仓）· 保证金 ${sizing['margin']:.2f} · "
            f"强平价 ≈ {fmt(sizing['liq_price'])} (距入场 {sizing['liq_dist_pct']:.1f}%)")
    if sizing.get('lev_stepped') and sizing['leverage'] < sizing.get('lev_max', sizing['leverage']):
        line += f" · 杠杆已从 {sizing['lev_max']:g}× 下调：强平价需在止损之外留出缓冲"
    return line


def sizing_line(sizing, settings, base, equity, margins):
    """«余额 $X → 含费风险 $Y → 仓位 $Z（N 枚），保证金 5× $M»。余额为 BingX 真实权益（如可用），
    否则为设置中的本金（标注“本金（设置）”）。风险已包含起步期与风控保护乘数。"""
    bal = float(equity) if equity else float(settings['deposit_usd'])
    label = '余额' if equity else '本金（设置）'
    extra = f" [止损 ${sizing['price_risk_usd']:.2f} + 手续费 ${sizing['cost_usd']:.2f}]" if 'price_risk_usd' in sizing else ''
    return (f"{label} ${bal:.2f} → 含费风险 ${sizing['real_risk_usd']:.2f} ({sizing['real_risk_pct']:.2f}%){extra} → "
            f"仓位 ${sizing['notional']:.2f} ({sizing['qty']:g} {base}), 保证金 {margins}")


def format_message(row, sizing, regime, settings, priority=False, grade=None, time_exit=None, stage=None, equity=None,
                   protect=None, flags=None, majors=None, exit_lines=None, streak=None, b_tag=None, limit=None, early=None):
    side = row['side'].upper()
    mark = f" [{grade['grade']}]" if grade else ''
    if b_tag:                                       # 例外「TRANSITION 下的 B 级空单」：标题里明确标注
        mark = f" [{grade['grade'] if grade else 'B'} · {b_tag['regime']} · 风险 {b_tag['risk']:g}%]"
    head = (f'🟢 交易信号{mark} — LONG' if side == 'LONG' else f'🔴 交易信号{mark} — SHORT')
    base = row['symbol']
    stop, take, ref = row['stop'], row.get('take'), row['reference_close']
    sgn = '−' if side == 'LONG' else '+'
    rr = ''
    if take and abs(ref - stop) > 0:
        rr = f" · RR {abs(take - ref) / abs(ref - stop):.1f}"
    margins = ' · '.join(f"{lv}× ${m:.2f}" for lv, m in sizing['margins'].items())
    risk_pct = float(settings['risk_pct'])
    weight = f"权重 {risk_pct:g}% 风险" + (' · ⭐ 优先' if priority else '')
    lines = [head,
             f"{base}-USDT · {row['frame']}",
             (f"入场：限价单 post-only {fmt(limit['price'])} ({'+' if side == 'SHORT' else '−'}{limit['offset_pct']:.2f}% 相对 {fmt(ref)}; "
              f"挂单费 {limit['maker_pct']:g}% 代替 {limit['taker_pct']:g}% — 手续费约减半) · "
              f"若 {limit['valid_bars']} 根 {row['frame']} K线内未成交则取消" if limit else
              f"入场 ≈ {fmt(ref)} (下一根K线开盘价; 市价单或附近限价单)"),
             f"止损: {fmt(stop)} ({sgn}{sizing['stop_pct']:.2f}% 相对入场价)",
             (f"止盈: {fmt(take)}{rr}" if take else '止盈: 无'),
             sizing_line(sizing, settings, base, equity, margins),
             leverage_line(sizing)]
    if limit and limit.get('market'):
        mk = limit['market']
        lines.append(f"市价单（若限价未成交）：仓位 ${mk['notional']:.2f}, 含费风险 "
                     f"${mk['real_risk_usd']:.2f} ({mk['real_risk_pct']:.2f}%)")
    if sizing.get('capped'):
        lines.append(f"⚠️ 仓位受杠杆 {sizing['leverage']:g}× 限制（按计划需 "
                     f"{sizing['needed_leverage']:.1f}×）：风险 ${sizing['real_risk_usd']:.2f} 而非 ${sizing['risk_usd']:.2f}")
    lines += [f"模型: {row['strategy']} · {weight}"]
    if grade:
        lines.append(f"评级 {grade['grade']} · 评分 {grade['score']:g}/9")
    lines.append(f"BTC 4H: {regime}")
    if b_tag:
        lines.append(f"⚠️ 例外: B 级做空, BTC 4H {b_tag['regime']} — 风险上限 {b_tag['risk']:g}%, 杠杆 ≤ {b_tag['lev']:g}×")
    if stage:
        lines.append(stage_line(stage, settings) + (f" · 早期全额风险 {early:g}% (A 级, ≥5 笔起步期交易)" if early else ''))
    ext = flags_line(flags)
    if ext:
        lines.extend(ext)
    if streak:
        lines.append(f"连胜 {streak[0]}✅ → 风险 {streak[1]:g}%")
    if exit_lines:
        lines.extend(exit_lines)
    if majors:
        lines.append('模式: 仅主流币 (' + majors + ')')
    if protect:
        lines.append(f"风控保护: 风险 ×{protect:g} (当日结果低于阈值)")
    if time_exit:
        hours = time_exit * FRAME_MS.get(row['frame'], 3_600_000) / 3_600_000
        lines.append(f"按时间出场: {time_exit} 根 {row['frame']} K线后 (~{hours:g}h), 若无止盈/止损")
    lines += sizing['notes']
    lines.append('机器人不会自动下单: 决策与执行由你负责。请立即设好止损。')
    return '\n'.join(lines)


def _trade_index(paper, lab):
    idx = {}
    for source in (paper, lab):
        for t in (source or {}).get('trades', []):
            if isinstance(t, dict) and 'id' in t:
                idx[t['id']] = t
    return idx


WEEK_MS = 7 * DAY_MS


def _has_open_duplicate(entries, index, row, now):
    """确实，如果同一硬币和型号已经有未封闭的论文信号（仅限发货或追踪）。"""
    for book in entries:
        for sid, v in book.items():
            if sid == row['id'] or v.get('symbol') != row['symbol'] or v.get('strategy') != row['strategy']:
                continue
            if v.get('status') == 'closed':
                continue
            t = index.get(sid)
            if t is None:
                if now - v.get('ts', 0) < 48 * 3_600_000:   # 不在日志中 - 我们认为它开放 48 小时
                    return True
            elif t.get('status') in ('pending', 'open'):
                return True
    return False


# ---------- 结果和自适应权重的纸质记录 ----------

def account_modes(v, t, market, s):
    """R 在所有模式下关闭事务 出场 （A 的普通/partial_be/金字塔）并按 s['exit_mode'] 计算 v['r']。"""
    bars = market.get((t.get('symbol'), t.get('frame')))
    try:
        rp = exit_sim.simulate(t, bars, 'plain')
        rb = exit_sim.simulate(t, bars, 'partial_be', s['partial_be'])
        ry = None
        pump = v.get('strategy') == 'PUMP_FADE_SHORT_15M_1H'
        if (v.get('grade') == 'A' or pump) and (float(v.get('risk_pct') or 0) > 0 or pump):
            ry = exit_sim.simulate(t, bars, 'pyramiding', pyr=s['pyramiding'],
                                   risk_pct=float(v.get('risk_pct') or 0) or float(s['risk_pct']),
                                   stage=v.get('stage', 'full'))
    except Exception:
        return
    if rb is None:
        return
    v['r_plain'], v['r_pbe'] = round(rp, 4), round(rb, 4)
    if ry is not None:
        v['r_pyr'] = round(ry, 4)
    mode = s.get('exit_mode', 'partial_be')
    pick = {'partial_be': rb, 'plain': rp, 'pyramiding': ry if ry is not None else rp}.get(mode, rb)
    v['r'] = round(float(pick), 6)
    v['exit_mode'] = mode if (mode != 'pyramiding' or ry is not None) else 'plain'
    tcfg = s.get('trailing_runner') or {}
    if mode == 'partial_be' and tcfg.get('enabled'):
        try:
            rt = exit_sim.simulate_trail(t, bars, s['partial_be'], tcfg)
        except Exception:
            rt = None
        if rt is not None:
            r_t, done, exit_ms, ran = rt
            v['r_trail'] = round(float(r_t), 4)
            v['r'] = round(float(r_t), 6)
            v['exit_mode'] = 'partial_trail'
            if ran:
                v['exit_reason'] = 'trail'
            if done:
                v['closed_ms'] = int(exit_ms)
            else:
                v['status'] = 'runner'                      # 其余的仍然落后——结果不是最终的


def update_outcomes(book, index, now, market=None, s=None):
    """填写跟踪结果 信号 来自纸质杂志（入场/止损/止盈/timeout由日志本身计算
    根据每个模型的保留规则）。未包含（无效）的交易将从会计中删除。"""
    for sid in list(book):
        v = book[sid]
        if v.get('status') == 'closed':
            continue
        t = index.get(sid)
        if t is None:
            continue
        if t.get('status') == 'closed' and isinstance(t.get('net_r'), (int, float)):
            was_runner = v.get('status') == 'runner'
            v['status'] = 'closed'
            v['r'] = float(t['net_r'])
            v['closed_ms'] = int(t['exit_ms']) if isinstance(t.get('exit_ms'), int) else now
            v['exit_reason'] = t.get('reason')
            if market is not None and s is not None:
                account_modes(v, t, market, s)
                if was_runner and v.get('status') != 'runner' and v.get('exit_mode') != 'partial_trail':
                    v['status'] = 'runner'                  # K线 没有要重新计算的跑步者 - 我们正在等待下一个 回测
                    if now - v.get('closed_ms', now) > 7 * DAY_MS:
                        v['status'] = 'closed'
        elif t.get('status') == 'invalid':
            del book[sid]


def signal_only_cfg(s):
    return dict((s.get('protection') or {}).get('signal_only') or {})


def signal_trades(ps, acct, s):
    """与 SENT 相关的 BingX 账户交易 信号 扫描仪（仅在内存中）。
    -> 带有 signal_id 字段的已关闭/打开交易列表，如果没有交易历史记录，则为“无”（然后是您自己的扫描仪帐户）。
    匹配：相同的符号和相同的边 信号 来自“已发送”；位置已在窗口中打开
    [发送时间 信号 − 最小导程；发送时间+窗口]，其中窗口= valid_bars限制 入场 × TF 信号
    + extra_bars × TF（取消周期入场+ margin)，但不小于 min_window_min 且不大于 max_window_hours。
    每笔交易和每 信号 使用一次（首先是时间最接近的对）。价格 入场 不比较。"""
    if not acct or acct.get('trades') is None:
        return None
    cfg = signal_only_cfg(s)
    lead = float(cfg.get('lead_min', 5)) * 60_000
    vb = int(((s.get('limit_entry') or {}).get('valid_bars', 2)) or 2)
    extra = int(cfg.get('extra_bars', 1))
    lo_w = float(cfg.get('min_window_min', 60)) * 60_000
    hi_w = float(cfg.get('max_window_hours', 12)) * 3_600_000
    sigs = []
    for sid, v in (ps.get('sent') or {}).items():
        if not v.get('ts') or not v.get('side') or not v.get('symbol'):
            continue
        frame = str(sid).split(':')[1] if str(sid).count(':') >= 2 else '1h'
        step = FRAME_MS.get(frame, 3_600_000)
        win = min(max((vb + extra) * step, lo_w), hi_w)
        sigs.append({'id': sid, 'sym': portfolio.base_symbol(v['symbol']), 'side': str(v['side']).upper(),
                     't': int(v['ts']), 'win': win})
    pairs = []
    trades = list(acct.get('trades') or [])
    for i, tr in enumerate(trades):
        for j, sg in enumerate(sigs):
            if portfolio.base_symbol(tr.get('sym')) != sg['sym'] or str(tr.get('side')).upper() != sg['side']:
                continue
            dt = int(tr.get('entry_t') or 0) - sg['t']
            if -lead <= dt <= sg['win']:
                pairs.append((abs(dt), i, j))
    used_t, used_s = set(), set()
    out = []
    for _, i, j in sorted(pairs):
        if i in used_t or j in used_s:
            continue
        used_t.add(i); used_s.add(j)
        out.append(dict(trades[i], signal_id=sigs[j]['id']))
    return out


def signal_only_day_pct(matched, now, base):
    """UTC 日结果（以基数百分比表示）：仅通过以下方式实现已平仓交易的盈亏 信号，当天休市。"""
    day0 = now // DAY_MS * DAY_MS
    pnl = sum(float(t.get('pnl') or 0.0) for t in matched
              if t.get('closed') and t.get('exit_t') and int(t['exit_t']) >= day0)
    return pnl / base * 100 if base > 0 else 0.0


def signal_only_drawdown(matched, since_ms, base):
    """（带有since_ms的纯实现PnL，有条件“权益”，有条件的“峰值”）用于已关闭的交易 信号.
    曲线=基础+累积盈亏； 回撤 根据曲线的最大值计算。不涉及手动交易。"""
    rows = sorted((t for t in matched if t.get('closed') and t.get('exit_t') and int(t['exit_t']) >= int(since_ms or 0)),
                  key=lambda t: int(t['exit_t']))
    cum = peak = 0.0
    for t in rows:
        cum += float(t.get('pnl') or 0.0)
        peak = max(peak, cum)
    return cum, base + cum, base + peak


def realized_today(sent, now, default_risk):
    """（R 总和，结果为 % 本金，已关闭的数量）由发送 信号，于当天 UTC 关闭。"""
    day0 = now // DAY_MS * DAY_MS
    total_r, pct, closed = 0.0, 0.0, 0
    for v in sent.values():
        if v.get('status') == 'closed' and v.get('closed_ms', 0) >= day0:
            total_r += v['r']
            pct += v['r'] * float(v.get('risk_pct', default_risk))
            closed += 1
    return total_r, pct, closed


def rolling_stats(results, now, w):
    """results: [{'r':..,'closed_ms':..}]。窗口：最后 window_trades 平仓交易；如果他们的数量较少 -
    当天最后一个fallback_days 的交易。"""
    results = sorted(results, key=lambda x: x['closed_ms'])
    n_window = int(w['window_trades'])
    if len(results) >= n_window:
        chosen = results[-n_window:]
    else:
        chosen = [x for x in results if x['closed_ms'] >= now - int(w['fallback_days']) * DAY_MS]
    rs = [x['r'] for x in chosen]
    wins = sum(r for r in rs if r > 0)
    losses = -sum(r for r in rs if r < 0)
    n = len(rs)
    pf = None if n == 0 else (wins / losses if losses > 0 else (99.0 if wins > 0 else 0.0))
    return {'n': n, 'total_r': round(sum(rs), 3), 'avg_r': round(sum(rs) / n, 4) if n else None,
            'pf': round(pf, 3) if pf is not None else None,
            'wr_pct': round(100 * sum(1 for r in rs if r > 0) / n, 1) if n else None}


def risk_cap(model, s):
    """模型风险上限：一般risk_pct，而low_priority_models有自己的。"""
    cap = float(s['risk_pct'])
    lp = s.get('low_priority_models') or {}
    if model in lp:
        cap = min(cap, float(lp[model]))
    return cap


def default_risk(model, s):
    w = s['weighting']
    return min(float(w['default_risk_pct'].get(model, w['default_risk_pct_other'])), risk_cap(model, s))


def compute_weights(models, results_by_model, prev, now, s, paper_models=()):
    """重新计算权重（UTC 每天一次）。返回{型号： {...stats, risk_pct, paused, priority, status}}.
    paper_models — 仅纸质会计：风险 0，状态“纸质”，单独统计 过滤 比特币模式。"""
    w = s['weighting']
    lp = s.get('low_priority_models') or {}
    out = {}
    for m in models:
        st = rolling_stats(results_by_model.get(m, []), now, w)
        was_paused = bool((prev or {}).get(m, {}).get('paused'))
        paused = was_paused
        exempt_pause = m in set(w.get('adaptive_pause_exempt_models') or [])
        if exempt_pause:
            paused = False
        if exempt_pause:
            pass
        elif st['n'] >= int(w['pause_min_trades']) and st['pf'] is not None and st['pf'] < float(w['pause_pf']):
            paused = True
        elif was_paused and (st['n'] == 0 or (st['pf'] is not None and st['pf'] >= float(w['unpause_pf']))):
            paused = False
        out[m] = dict(st, paused=paused, priority=False, risk_pct=default_risk(m, s), basis='default',
                      low_priority=m in lp, paper=False)
    # 仅在主要模型中选择“最佳”模型（low_priority无法接收⭐）
    ready = [m for m in models if out[m]['n'] >= int(w['min_trades']) and not out[m]['paused'] and m not in lp]
    best = None
    pos = [m for m in ready if out[m]['avg_r'] > 0]
    if pos:
        best = max(pos, key=lambda m: (out[m]['avg_r'], out[m]['n']))
    for m in models:
        o = out[m]
        if o['paused']:
            o['risk_pct'] = 0.0; o['basis'] = 'paused'
        elif o['n'] >= int(w['min_trades']):
            if m == best:
                o['risk_pct'], o['priority'], o['basis'] = float(w['priority_risk_pct']), True, 'best_avg_r'
            elif o['avg_r'] > 0:
                o['risk_pct'], o['basis'] = float(w['positive_risk_pct']), 'avg_r_positive'
            else:
                o['risk_pct'], o['basis'] = float(w['nonpositive_risk_pct']), 'avg_r_nonpositive'
            o['risk_pct'] = min(o['risk_pct'], risk_cap(m, s))
        o['status'] = '暂停' if o['paused'] else ('优先' if o['priority'] else '活跃的')
    blocked_long = set(s.get('block_btc_4h_regimes_long') or [])
    for m in paper_models:
        res = results_by_model.get(m, [])
        st = rolling_stats(res, now, w)
        flt = rolling_stats([x for x in res if x.get('regime') not in blocked_long
                             and x.get('shock') != 'DOWN' and x.get('atr_flag') in (None, 'OK')], now, w)
        ready = (st['n'] >= int(s['promote_min_trades']) and st['pf'] is not None
                 and st['pf'] > float(s['promote_min_pf']))
        out[m] = dict(st, paused=False, priority=False, risk_pct=0.0, basis='paper_only', paper=True,
                      low_priority=False, status='paper', regime_filtered=flt, promote_ready=bool(ready))
    return out


def model_weight(weights, model, s):
    """节省模型重量；如果尚未重新计算，则使用默认值。"""
    if not s['weighting'].get('enabled', True):
        return {'risk_pct': risk_cap(model, s), 'paused': False, 'priority': False, 'avg_r': None, 'n': 0}
    o = (weights or {}).get('models', {}).get(model)
    if o:
        if o.get('paused') and model in set(s['weighting'].get('adaptive_pause_exempt_models') or []):
            # 排除模型的已保存暂停将立即删除（我们不等待每日重新计算）
            o = dict(o, paused=False, risk_pct=default_risk(model, s), basis='pause_exempt', status='活跃的')
        return dict(o, risk_pct=min(float(o.get('risk_pct', 0)), risk_cap(model, s)))
    return {'risk_pct': default_risk(model, s), 'paused': False, 'priority': False, 'avg_r': None, 'n': 0}


def _stat_line(o):
    return (f"n={o['n']} · 胜率 {o['wr_pct']:.0f}% · {o['total_r']:+.1f}R · PF {o['pf']:.2f}"
            if o['n'] else 'n=0（暂无已平仓交易）')


def promotion_candidates(ps, now, s):
    """纸质 -> 已关闭纸质交易的实时候选人： {'ready': [...], 'near': [...]}.
    标准：PF > min_pf； 'ready' - n >= min_trades AND >= min_days 从模型的第一个纸质交易开始； 'near' - [near_min, min_trades) 中的 n。
    只是一个建议：没有什么会自动改变。"""
    cfg = s['promotion']
    by, first = {}, {}
    for v in (ps.get('paper') or {}).values():
        m = v.get('strategy')
        if not m:
            continue
        first[m] = min(first.get(m, v.get('ts', now)), v.get('ts', now))
        if v.get('status') == 'closed' and isinstance(v.get('r'), (int, float)):
            by.setdefault(m, []).append(float(v['r']))
    out = {'ready': [], 'near': []}
    for m in sorted(set(s.get('paper_only_models') or []) | set(by)):
        if m in set(s.get('active_models') or []):
            continue
        st = pf_stats(by.get(m, []))
        n, pf = st['n'], st['pf']
        days = round((now - first[m]) / DAY_MS, 1) if m in first else 0.0
        row = {'model': m, 'n': n, 'pf': pf, 'wr_pct': st['wr_pct'], 'total_r': st['total_r'], 'days': days,
               'wr_low': st['wr_pct'] is not None and st['wr_pct'] < float(cfg.get('wr_warn', 45.0))}
        if pf is None or pf <= float(cfg.get('min_pf', 1.3)):
            continue
        if n >= int(cfg.get('min_trades', 25)) and days >= float(cfg.get('min_days', 14)):
            out['ready'].append(row)
        elif int(cfg.get('near_min_trades', 15)) <= n < int(cfg.get('min_trades', 25)) or (
                n >= int(cfg.get('min_trades', 25)) and days < float(cfg.get('min_days', 14))):
            row['why'] = '历史跨度不足' if n >= int(cfg.get('min_trades', 25)) else '交易样本偏少'
            out['near'].append(row)
    for k in out:
        out[k].sort(key=lambda r: (-(r['pf'] or 0), -r['n']))
    return out


def promotion_lines(c, s):
    """拼装「🎓 可晋升候选」文本（仅建议）。"""
    if not c:
        return []
    cfg = s['promotion']
    mode = str(cfg.get('mode', 'suggest'))
    head = '🎓 可晋升候选（仅供参考' + ('; 自动模式未启用' if mode != 'suggest' else '') + ')'
    lines = [head]

    def fmt(r, why=None):
        wr = f"胜率 {r['wr_pct']:.0f}%" if r.get('wr_pct') is not None else '胜率 —'
        flag = ' ⚠️ 胜率 < 45%' if r['wr_low'] else ''
        return (f"• {r['model']}: PF {r['pf']:.2f} · n={r['n']} · {wr}{flag} · {r['total_r']:+.1f}R · {r['days']:g} 天"
                + (f" · {why}" if why else ''))
    if c['ready']:
        for r in c['ready']:
            lines.append(fmt(r))
        w = float(cfg.get('weight_pct', 1.0))
        lines.append("启用方法（手动编辑 settings.json）：把 " + ', '.join(f'"{r["model"]}"' for r in c['ready'])
                     + " 加入 “active_models”，并从 “paper_only_models” 中移除。基础风险由代码中的 "
                     "`default_risk` 指定，settings.json 里没有单独权重：新模型会先按基础风险运行"
                     "（起步期 ≤1%，满额 2%），之后由自适应权重接管。")
    else:
        lines.append(f"暂无达标候选（需 PF >{float(cfg.get('min_pf', 1.3)):g}, n ≥ {int(cfg.get('min_trades', 25))}, "
                     f"模拟期 ≥ {float(cfg.get('min_days', 14)):g} 天）。")
    if c['near']:
        lines.append('接近达标（PF 合格，样本不足）：')
        for r in c['near']:
            lines.append(fmt(r, r.get('why')))
    return lines


def weekly_summary_text(weights, summary=None, stage_text=None):
    lines = ['📊 每周总结（滚动窗口：最近交易/14 天）']
    if stage_text:
        lines.append(stage_text)
    models = (weights or {}).get('models', {})
    for m, o in sorted(models.items(), key=lambda kv: (kv[1].get('paper', False), kv[0])):
        if o.get('paper'):
            line = f"{m} [模拟]: {_stat_line(o)}"
            f = o.get('regime_filtered') or {}
            if f.get('n'):
                line += f" · 配合过滤: n={f['n']}, {f['total_r']:+.1f}R, PF {f['pf']:.2f}"
            if o.get('promote_ready'):
                line += ' · ✅可晋升实盘'
            lines.append(line)
        else:
            tag = ' (低优先)' if o.get('low_priority') else ''
            lines.append(f"{m}{tag}: {_stat_line(o)} · 风险 {o['risk_pct']:g}% · {o['status']}")
    if summary:
        gl = []
        for g in ('A', 'B', 'C'):
            st = (summary.get('live_sent', {}).get('by_grade', {}) or {}).get(g) or \
                 (summary.get('tracked_not_sent', {}).get('by_grade', {}) or {}).get(g)
            if st and st['n']:
                tag = '' if g in (summary.get('live_sent', {}).get('by_grade') or {}) else ' (未发送)'
                gl.append(f"{g}{tag}: n={st['n']}, {st['total_r']:+.1f}R, PF {st['pf']:.2f}")
        if gl:
            lines.append('评级: ' + ' · '.join(gl))
        fl = []
        for k in ('PASS', 'FAIL'):
            st = (summary.get('funding_all') or {}).get(k)
            if st and st['n']:
                fl.append(f"{k}: n={st['n']}, {st['total_r']:+.1f}R, PF {st['pf']:.2f}")
        if fl:
            lines.append('资金费率过滤（全部已平仓实盘+模拟交易）： ' + ' · '.join(fl))
        agree = []
        for lab, key in (('CVD 4h', 'cvd4h_agree'), ('CVD 1h', 'cvd1h_agree')):
            g = (summary.get('cvd_scales') or {}).get(key) or {}
            part = [f"{k}: n={st['n']}, PF {st['pf']:.2f}" for k, st in sorted(g.items()) if k in ('AGREE', 'DISAGREE') and st['n']]
            if part:
                agree.append(f"{lab} " + ' / '.join(part))
        if agree:
            lines.append('CVD 方向一致/背离（实盘+模拟）： ' + ' · '.join(agree))
        if summary.get('ranking'):
            lines.extend(ranking_lines(summary['ranking']))
        if summary.get('promotion'):
            lines.extend(promotion_lines(summary['promotion'], DEFAULTS))
        em = summary.get('exit_modes')
        if em:
            parts = [f"{k}: {em[k]['total_r']:+.1f}R, PF {em[k]['pf']:.2f}" for k in ('plain', 'partial_be', 'partial_trail', 'pyramiding') if k in em and em[k]['n']]
            lines.append(f"⚖️ 出场模式对比（已平仓 A 级信号, n={em['n']}): " + ' | '.join(parts))
        lr = summary.get('loss_reasons') or {}
        if lr.get('losses'):
            lines.append(f"🧾 常见亏损原因（实盘, 近 14 天 {lr['losses']} 笔无盈利; 基于注释事实）： " +
                         ', '.join(f'{k} ×{n}' for k, n in list(lr['counts'].items())[:5]))
        wi = whatif_lines(summary.get('whatif'))
        if wi:
            lines.extend(wi)
        ml = summary.get('momentum_ls')
        if ml:
            lines.append(f"📈 MOMENTUM_LS_PORTFOLIO [模拟]：净值 {ml['equity']:.2f} ({ml['return_pct']:+.2f}%), "
                         f"调仓 {ml['rebalances']} 次, 手续费 {ml['fees_paid']:.2f}, funding {ml['funding_net']:+.2f}")
    return '\n'.join(lines)


# ----------时间 出场、ATR、BTC震荡、 评级 ----------

ACCOUNT = None        # 帐户快照（bingx_account.snapshot）-放置scanner.py；只存在于记忆中
CVD_PROVIDER = None   # 把scanner.py(cvd_flow.Provider);无 -> 未写入 CVD 标记


def cvd_note(row, s):
    """CVD注释 信号 （斜率、散度、与当事人的协议）；对于任何错误 - {}."""
    try:
        return cvd_flow.annotate(CVD_PROVIDER, row, s['cvd'])
    except Exception:
        return {}


FUNDING = None        # {'BTC': {'pct8h': ..}- put Scanner.py (deriv_data.Feed.funding());无 -> 资金未写


def funding_note(row, s):
    """资金（8小时的%）和资金通行证通过/失败/不适用 信号;对于任何错误 - {}."""
    try:
        cfg = s['funding_filter']
        if not cfg.get('enabled', True):
            return {}
        r = (FUNDING or {}).get(row['symbol'])
        pct = r['pct8h'] if r else None
        out = {'funding_pass': deriv_data.funding_pass(row['side'], pct, cfg)}
        if pct is not None:
            out['funding_pct8h'] = round(pct, 4)
        return out
    except Exception:
        return {}


def loss_reasons(v):
    """基于保存的标记的客观事实“反对交易的内容”（没有模型中的评级和文本）。"""
    out = []
    for key, bad, name in (('cvd4h_agree', 'DISAGREE', 'CVD 4h 背离'), ('cvd1h_agree', 'DISAGREE', 'CVD 1h 背离'),
                           ('f_ema50', 'FAIL', 'EMA50 4H'), ('f_ema200', 'FAIL', 'EMA200 4H'), ('f_st', 'FAIL', 'Supertrend 4H'),
                           ('f_rsi', 'FAIL', 'RSI 4H'), ('funding_pass', 'FAIL', 'funding')):
        if v.get(key) == bad:
            out.append(name)
    if v.get('atr_flag') not in (None, 'OK'):
        out.append('ATR')
    if v.get('shock') not in (None, 'NONE'):
        out.append('BTC 异动')
    if (v.get('btc_move_pct') is not None and abs(v['btc_move_pct']) >= 0.5
            and (v['btc_move_pct'] > 0) != (str(v.get('side', '')).upper() == 'LONG')):
        out.append('BTC 走势逆行')
    return out


def btc_move_during(market, start_ms, end_ms):
    """BTC 每小时开盘价变化 (%) K线 入场 直至最后闭馆时间结束 K线 交易结束时。"""
    bars = sorted(market.get(('BTC', '1h')) or [], key=lambda b: b['t'])
    a = next((b for b in bars if b['t'] <= start_ms < b['t'] + 3_600_000), None)
    z = [b for b in bars if b['t'] + 3_600_000 <= end_ms]
    if not a or not z or z[-1]['t'] < a['t']:
        return None
    return round((z[-1]['c'] / a['o'] - 1) * 100, 2)


def review_notes(ps, market, now, s, pf_trades=None):
    """每次不盈利关闭直播后的“📝分析”-信号：仅基于已保存数据的事实（规则，无人工智能）。
    每一次 信号 （rv 标志）。如果交易在 BingX 上撮合 - 滑点 入场 （仅在电报中）。"""
    cfg = s['review']
    out = []
    if not cfg.get('enabled', True):
        return out
    real = {tr.get('signal_id'): tr for tr in (pf_trades or []) if tr.get('signal_id')}
    for sid, v in ps['sent'].items():
        if v.get('status') != 'closed' or v.get('rv') or v.get('r', 0) > -float(cfg.get('min_loss_r', 0.3)):
            continue
        v['rv'] = True
        if now - v.get('closed_ms', now) > 6 * 3_600_000 or not v.get('side'):
            continue
        frame = frame_of_model(v['strategy'])
        step = FRAME_MS.get(frame, 3_600_000)
        sig = v.get('sig_ms') or v.get('ts', now)
        entry_ms = sig + step
        bars = max(1, round((v['closed_ms'] - entry_ms) / step))
        if market:
            v['btc_move_pct'] = btc_move_during(market, entry_ms, v['closed_ms'])
        why = loss_reasons(v)
        reason = {'stop': '触发止损', 'both_stop_first': '触发止损',
                  'time_exit': '按时间出场', 'timeout': '按时间出场'}.get(v.get('exit_reason'), str(v.get('exit_reason')))
        lines = [f"📝 复盘：{v['symbol']} {v['side'].upper()} {v['r']:+.1f}R · {v['strategy']}",
                 f"• {reason}：入场后经过 {bars} 根 {frame} K线 (~{bars * step / 3_600_000:g}h)",
                 '• 不利因素：' + (', '.join(why) if why else '无 — 所有注释过滤均未反对')]
        if v.get('btc_move_pct') is not None:
            lines.append(f"• 持仓期间 BTC：{v['btc_move_pct']:+.2f}%")
        lines.append(f"• 评级 {v.get('grade', '—')} · BTC 4H: {v.get('regime', '—')}")
        tr = real.get(sid)
        if tr and tr.get('entry') and v.get('entry'):
            adverse = (tr['entry'] / v['entry'] - 1) * 100 * (1 if v['side'].upper() == 'LONG' else -1)
            lines.append(f"• 滑点（入场 vs 信号）：{adverse:+.2f}% ({'较差' if adverse > 0 else '更优或持平'})")
        out.append(('PUBLIC_REVIEW:' + sid, '\n'.join(lines)))
    return out


def failure_counts(ps, now, days=14):
    """未发送/无收益的计数 {原因: n}，统计最近 “days” 天已平仓的实盘信号（基于已保存的标志）。"""
    n, cnt = 0, {}
    for v in ps['sent'].values():
        if v.get('status') == 'closed' and v.get('r', 0) < 0 and v.get('closed_ms', 0) >= now - days * DAY_MS:
            n += 1
            rs = loss_reasons(v) or ['不 过滤 反对']
            for r in rs:
                cnt[r] = cnt.get(r, 0) + 1
    return n, dict(sorted(cnt.items(), key=lambda kv: -kv[1]))


# ---------------- 连胜，计划 出场，部分注视/添加警报----------------
def _early_pf(ps, acct, s):
    """匹配 BingX 交易 信号 （在内存中） - 在计算一系列胜利的大小之前必需的。"""
    if not (acct and acct.get('trades') is not None and s['account'].get('portfolio', True)):
        return None
    try:
        acfg = s['account']
        return portfolio.match(acct['trades'], portfolio.signal_view(ps['sent']),
                               window_ms=int(float(acfg.get('match_window_hours', 2)) * 3_600_000),
                               price_tol=float(acfg.get('match_price_tol_pct', 1.0)) / 100)
    except Exception:
        return None


def result_series(ps, pf_trades, since_ms=0):
    """[(time, R, Reason)] 升序时间：如果帐户历史记录可用，则真实关闭的 BingX 交易，否则发送 信号.
    交易匹配信号机器人，给它 R；手册（无 止损 bot) — ±1.0，根据纯 PnL 的符号（考虑佣金），零 — 中性。
    仅考虑不早于since_ms（账户开始日期，account.count_trades_since）结束的交易。"""
    real = []
    for tr in (pf_trades or []):
        if not tr.get('closed') or not tr.get('exit_t') or int(tr['exit_t']) < int(since_ms or 0):
            continue
        if tr.get('r') is not None:
            real.append((tr['exit_t'], float(tr['r']), None))
        elif isinstance(tr.get('pnl'), (int, float)) and tr['pnl'] != 0:           # 手动交易：通过 PnL 符号显示盈利/亏损
            real.append((tr['exit_t'], 1.0 if tr['pnl'] > 0 else -1.0, 'manual'))
    real.sort(key=lambda x: x[0])
    if real or pf_trades is not None:
        return real, 'account'
    sig = sorted((v['closed_ms'], float(v['r']), v.get('exit_reason')) for v in ps['sent'].values()
                 if v.get('status') == 'closed' and isinstance(v.get('r'), (int, float)) and v.get('closed_ms'))
    return sig, 'signals'


def win_streak(series, cfg):
    """自结束以来连续盈利平仓交易数量（R>0）。损失（R<0）打破了系列； 出场 零左右的时间
    (|R| <neutral_abs_r) 不扩展或重置。"""
    neutral = float(cfg.get('neutral_abs_r', 0.1))
    n = 0
    for _, r, reason in reversed(series[-int(cfg.get('lookback', 30)):]):
        if abs(r) < neutral and (reason in (None, 'time_exit', 'timeout')):
            continue
        if r > 0:
            n += 1
        else:
            break
    return n


def streak_info(ps, acct, s, now, day_pct, tier, halted, pf_trades=None):
    """{'n', 'active', 'source'}：×连续“获胜”后风险增加；不适用于 风控保护 （每日结果 <= −reduce_at_pct）。"""
    cfg = s['streak_boost']
    if not cfg.get('enabled', True):
        return {'n': 0, 'active': False, 'source': None}
    series, source = result_series(ps, pf_trades, bingx_account.parse_date_ms((s.get('account') or {}).get('count_trades_since', '')))
    n = win_streak(series, cfg)
    blocked = bool(tier or halted or day_pct <= -float(s['protection'].get('reduce_at_pct', 2)))
    return {'n': n, 'active': n >= int(cfg.get('wins', 3)) and not blocked, 'source': source, 'blocked': blocked}


def boosted_risk(risk, cfg, cap=None):
    return min(float(risk) * float(cfg.get('factor', 1.5)), float(cap if cap is not None else cfg.get('max_risk_pct', 2.5)))


def risk_stage_choice(cfg, count, net_pnl, equity, peak):
    """新方案的风险阶段（仅内存）：{'stage': 1|2, 'base', 'a', 'cap', 'fallback', 'stepped_down', 'peak_known',
    'pnl_known'、'net_positive'、'count_ok'}。第 2 阶段：≥ stage2_min_trades 实际交易计数且净结果 > 0
    （没有结果数据 → 第 1 阶段）。 回撤 从峰值≥drawdown_step_down_pct→降低一级；从阶段 1 → 回退 (1%)。
    峰值未知 → 回撤 未检查（无数据 - 我们不会降低或增加）。"""
    n2 = int(cfg.get('stage2_min_trades', 10))
    pnl_known = isinstance(net_pnl, (int, float))
    net_pos = pnl_known and float(net_pnl) > 0
    count_ok = int(count or 0) >= n2
    st = 2 if (count_ok and net_pos) else 1
    known = isinstance(peak, (int, float)) and peak > 0 and isinstance(equity, (int, float)) and equity > 0
    dd = known and (float(peak) - float(equity)) / float(peak) * 100 >= float(cfg.get('drawdown_step_down_pct', 15.0))
    fallback, stepped = False, False
    if dd:
        if st == 2:
            st, stepped = 1, True
        else:
            fallback, stepped = True, True
    if fallback:
        fb = float(cfg.get('drawdown_fallback_risk_pct', 1.0))
        base, a = fb, fb
        cap = float(cfg.get('stage1_cap_pct', 3.0))
    elif st == 2:
        base, a, cap = float(cfg.get('stage2_risk_pct', 4.0)), float(cfg.get('stage2_a_risk_pct', 5.0)), float(cfg.get('stage2_cap_pct', 5.0))
    else:
        base, a, cap = float(cfg.get('stage1_risk_pct', 2.0)), float(cfg.get('stage1_a_risk_pct', 3.0)), float(cfg.get('stage1_cap_pct', 3.0))
    return {'stage': st, 'base': base, 'a': a, 'cap': cap, 'fallback': fallback, 'stepped_down': stepped, 'peak_known': known,
            'pnl_known': pnl_known, 'net_positive': net_pos, 'count_ok': count_ok}


def equity_tier(cfg, equity, peak):
    """风险等级从 权益 （仅内存）： {'idx','risk','stepped_down','peak_known'} 或无 权益).
    idx 0: < bounds[0]; idx 1: bounds[0]..bounds[1]; idx 2: > bounds[1]. 回撤 从峰值≥drawdown_step_down_pct→降低一级。
    峰值未知 → 底部步骤（无增加）。"""
    if not cfg or not cfg.get('enabled') or not equity or float(equity) <= 0:
        return None
    eq = float(equity)
    bounds = [float(x) for x in cfg.get('bounds_usd', [100.0, 150.0])]
    risks = [float(x) for x in cfg.get('risk_pct', [2.0, 2.5, 3.0])]
    idx = 0
    for i, bnd in enumerate(bounds):
        if (eq >= bnd) if i == 0 else (eq > bnd):
            idx = i + 1
    idx = min(idx, len(risks) - 1)
    stepped, known = False, isinstance(peak, (int, float)) and peak > 0
    if not known:
        idx = 0
    elif (float(peak) - eq) / float(peak) * 100 >= float(cfg.get('drawdown_step_down_pct', 15.0)) and idx > 0:
        idx, stepped = idx - 1, True
    return {'idx': idx, 'risk': risks[idx], 'stepped_down': stepped, 'peak_known': known}


def early_full_risk(cfg, model, grade, stage):
    """早期完全风险（例如 5 次交易后的 OI A 起步期)：risk_pct 或无。"""
    if not cfg or not cfg.get('enabled') or stage.get('name') != 'ramp':
        return None
    if model not in (cfg.get('models') or []) or grade not in (cfg.get('grades') or ['A']):
        return None
    if int(stage.get('count') or 0) < int(cfg.get('min_ramp_trades', 5)):
        return None
    return float(cfg.get('risk_pct', 2.0))


def limit_entry(row, s, bars=None):
    """仅限帖子限制 入场: {'price','offset_pct','maker_pct','taker_pct','valid_bars'} 或无。
    缩进= atr_frac×ATR(14) 通过 K线 TF 模型，在 [min_offset_pct; 内max_offset_pct] 价格百分比（无 ATR → 最小值）。"""
    cfg = s.get('limit_entry') or {}
    if not cfg.get('enabled'):
        return None
    ref = float(row['reference_close'])
    side = 1 if row['side'].upper() == 'LONG' else -1
    lo, hi = float(cfg.get('min_offset_pct', 0.05)), float(cfg.get('max_offset_pct', 0.1))
    off = lo
    if bars and len(bars) >= 15 and cfg.get('atr_frac'):
        atr = exit_sim.atr_series(bars[-60:], 14)[-1]
        if atr:
            off = min(max(float(cfg['atr_frac']) * atr / ref * 100, lo), hi)
    price = ref * (1 - side * off / 100)
    if (side == 1 and price <= float(row['stop'])) or (side == -1 and price >= float(row['stop'])):
        return None
    taker = float((s.get('fees') or DEFAULTS['fees']).get('taker_fee_pct', 0.05))
    return {'price': price, 'offset_pct': off, 'maker_pct': float(cfg.get('maker_fee_pct', 0.02)), 'taker_pct': taker,
            'valid_bars': int(cfg.get('valid_bars', 2))}


def _qty(x):
    return float(f'{x:.4g}')


def liq_guard_ok(parts, stop, side, lev, mmr, buf_pct):
    """强平 统一立场（孤立 保证金, 杠杆 lev）应该进一步 止损 + 缓冲区； 止损 在盈利区域 - 总是好的。"""
    qty = sum(q for q, _ in parts)
    avg = sum(q * e for q, e in parts) / qty
    stop_dist = side * (avg - stop) / avg
    if stop_dist <= 0:
        return True
    return (1 / lev - mmr) >= stop_dist + buf_pct / 100


def open_risk_usd(parts, stop, side):
    return sum(q * max(side * (e - stop) + exit_sim.FEE * (e + stop), 0.0) for q, e in parts)


def pyramid_plan(row, sizing, s, stage_name, equity_usd):
    """追加计划为 信号 评级 A: [{'n','trigger','stop','qty','usd','risk_usd','skip'}]。不变量：总分配风险
    <= max_total_risk_pct[阶段];添加<=初始后打开风险；面额上限=余额× 杠杆; 强平 统一立场。"""
    side = 1 if row['side'].upper() == 'LONG' else -1
    ent, stop0 = float(row['reference_close']), float(row['stop'])
    cfg = s['pyramiding']
    risk_usd = float(sizing['real_risk_usd'])
    fr = exit_sim.adds_plan(sizing['real_risk_pct'], stage_name, cfg)
    trig = [exit_sim.level(ent, stop0, side, 1.0), exit_sim.level(ent, stop0, side, 2.0)]
    be = exit_sim.be_price(ent, side)
    stops = [be, trig[0]]
    take = row.get('take')
    q0 = float(sizing['qty'])
    parts = [(q0, ent)]
    notional_left = float(equity_usd) * float(sizing['leverage']) - float(sizing['notional'])
    out = []
    for i in range(int(cfg.get('max_adds', 2))):
        p, st_ = trig[i], stops[i]
        item = {'n': i + 1, 'trigger': p, 'stop': st_, 'qty': 0.0, 'usd': 0.0, 'risk_usd': 0.0, 'skip': None}
        f = fr[i] if i < len(fr) else 0.0
        if i == 1 and take and ((side == 1 and take <= p) or (side == -1 and take >= p)):
            item['skip'] = '止盈 早期+2R'
        elif f <= 0:
            item['skip'] = '总风险限额'
        else:
            per = side * (p - st_) + exit_sim.FEE * (p + st_)
            qty = f * risk_usd / per if per > 0 else 0.0
            if qty * p > notional_left:
                qty = max(notional_left, 0.0) / p
            qty = _qty(qty)
            if qty <= 0:
                item['skip'] = '天花板 杠杆/面值'
            else:
                new_parts = parts + [(qty, p)]
                lev = float(sizing['leverage'])
                mmr = float(sizing.get('mmr', 0.005))
                if not liq_guard_ok(new_parts, st_, side, lev, mmr, float(s['leverage'].get('liq_buffer_pct', 1.5))):
                    item['skip'] = '强平 更近 止损'
                elif open_risk_usd(new_parts, st_, side) > risk_usd * 1.000001:
                    item['skip'] = '开放风险 > 初始风险'
                else:
                    item.update(qty=qty, usd=qty * p, risk_usd=qty * per)
                    parts = new_parts
                    notional_left -= qty * p
        out.append(item)
    return out


def exit_plan_lines(row, sizing, grade, s, stage_name, equity_usd):
    """（行为信号，添加计划|无）按模式 出场."""
    mode = s.get('exit_mode', 'partial_be')
    side = 1 if row['side'].upper() == 'LONG' else -1
    ent, stop0 = float(row['reference_close']), float(row['stop'])
    if mode == 'partial_be':
        cfg = s['partial_be']
        trig = exit_sim.level(ent, stop0, side, float(cfg.get('trigger_r', 1.0)))
        return [f"✂️ 达到 {fmt(trig)} (+1R): 平掉 {float(cfg.get('fraction', 0.5)) * 100:g}%, 止损移至保本 {fmt(exit_sim.be_price(ent, side))}"], None
    if mode == 'pyramiding' and grade == 'A':
        plan = pyramid_plan(row, sizing, s, stage_name, equity_usd)
        base = row['symbol']
        lines = []
        for it in plan:
            tag = f"+{it['n']}R"
            where = (f"止损移至保本 {fmt(it['stop'])}" if it['n'] == 1 else f"统一止损上移至+1R {fmt(it['stop'])}")
            if it['skip']:
                lines.append(f"➕ 加仓 {it['n']}: 于 {fmt(it['trigger'])} ({tag}) — 未计划 ({it['skip']})")
            else:
                lines.append(f"➕ 加仓 {it['n']}: 于 {fmt(it['trigger'])} ({tag}) → {where}, 加仓 {it['qty']:g} {base} (~${it['usd']:.2f})")
        lines.append('止盈对所有仓位统一 — 使用原始值')
        return lines, plan
    return [], None


def first_hit(bars, side, stop, lvl):
    """在触及之前价格首次达到lvl的柱线 止损 （在一个酒吧 优先 在 止损）；否则无。"""
    for b in bars:
        if (b['l'] <= stop) if side == 1 else (b['h'] >= stop):
            return None
        if (b['h'] >= lvl) if side == 1 else (b['l'] <= lvl):
            return b
    return None


def exit_alerts(ps, market, now, s, block_adds, open_syms):
    """开放直播提醒 -信号:partial_be —“+1R 实现：接近 50%， 止损在 保本”; 金字塔 (A) - “可以添加。”
    每次触发一次（标志 al1/al2），仅当 信号 仍然开放并且 止损 没有受到影响；观察 - 具有启动粒度。"""
    mode = s.get('exit_mode', 'partial_be')
    out = []
    if mode == 'plain':
        return out
    for sid, v in ps['sent'].items():
        if v.get('status') == 'closed' or not (v.get('side') and v.get('entry') and v.get('stop') and v.get('sig_ms')):
            continue
        frame = frame_of_model(v['strategy'])
        step = FRAME_MS.get(frame, 3_600_000)
        bars = [b for b in (market.get((v['symbol'], frame)) or []) if b['t'] >= v['sig_ms'] + step]
        if not bars:
            continue
        side = 1 if v['side'].upper() == 'LONG' else -1
        ent, stop0 = float(v['entry']), float(v['stop'])
        on_bingx = bool(open_syms and v['symbol'].upper() in open_syms)
        tail = ' (BingX 上该币种已有持仓。)' if on_bingx else ''
        if mode == 'partial_be':
            if v.get('al1'):
                continue
            trig = exit_sim.level(ent, stop0, side, float(s['partial_be'].get('trigger_r', 1.0)))
            hit = first_hit(bars, side, stop0, trig)
            if hit is None:
                continue
            v['al1'] = True
            if now - (hit['t'] + step) > 3 * 3_600_000:
                continue
            fr = float(s['partial_be'].get('fraction', 0.5))
            out.append(('PUBLIC_PBE:' + sid, f"✂️ {v['symbol']} {v['side'].upper()}: 已达 +1R ({fmt(trig)})。平掉 {fr * 100:g}% 仓位, "
                        f"止损移至保本 {fmt(exit_sim.be_price(ent, side))}; 剩余仓位 — 目标原止盈 {fmt(v.get('take')) if v.get('take') else ''} "
                        f"或按时间出场。{tail}"))
        elif mode == 'pyramiding' and v.get('grade') == 'A' and v.get('pyr_plan'):
            if block_adds:
                continue
            for it in v['pyr_plan']:
                flag = f"al{it['n']}"
                if v.get(flag) or it.get('skip'):
                    continue
                if it['n'] == 2 and not v.get('al1'):
                    continue
                hit = first_hit(bars, side, stop0, it['trigger'])
                if hit is None:
                    break
                v[flag] = True
                if now - (hit['t'] + step) > 3 * 3_600_000:
                    continue
                stop_txt = '保本' if it['n'] == 1 else '+1R'
                out.append((f"PUBLIC_PYR{it['n']}:" + sid,
                            f"➕ 可加仓 {v['symbol']} {v['side'].upper()}: 已达 +{it['n']}R ({fmt(it['trigger'])}). "
                            f"加仓 {it['qty']:g} 枚 (~${it['usd']:.2f}), 统一止损移至{stop_txt} {fmt(it['stop'])}. "
                            f"止盈保持不变。{tail}"))
    return out


def exit_modes_summary(ps, days=45):
    """模式对比 出场 在封闭的A-信号 (live+tracked): {'n', 'plain'|'partial_be'|'pyramiding': pf_stats}."""
    rows = [v for book in (ps.get('sent', {}), ps.get('virtual', {}), ps.get('paper', {})) for v in book.values()
            if v.get('status') == 'closed' and (v.get('grade') == 'A' or v.get('strategy') == 'PUMP_FADE_SHORT_15M_1H')
            and 'r_pbe' in v]
    if not rows:
        return None
    out = {'n': len(rows), 'plain': pf_stats([v['r_plain'] for v in rows]), 'partial_be': pf_stats([v['r_pbe'] for v in rows])}
    py = [v['r_pyr'] for v in rows if 'r_pyr' in v]
    if py:
        out['pyramiding'] = pf_stats(py)
    tr = [v['r_trail'] for v in rows if 'r_trail' in v]
    if tr:
        out['partial_trail'] = pf_stats(tr)
    return out


def time_exit_alerts(ps, market, now, s, open_syms):
    """对于每个发送的 信号，按时间关闭（N 没有 TP/SL K线): 一条消息“如果仓位已平仓，请手动平仓”
    仍然开放。”将 te_alert 存储在条目中 信号 （不再重复）；过期的（>3h）不会被发送。"""
    out = []
    for sid, v in ps['sent'].items():
        if (v.get('status') != 'closed' or v.get('exit_reason') not in ('time_exit', 'timeout') or v.get('te_alert')
                or not (v.get('side') and v.get('entry') and v.get('stop'))):
            continue
        v['te_alert'] = True
        if now - v.get('closed_ms', now) > 3 * 3_600_000:
            continue
        sym, side = v['symbol'], v['side'].upper()
        frame = frame_of_model(v['strategy'])
        bars = market.get((sym, frame)) or []
        px = bars[-1]['c'] if bars else None
        risk = abs(float(v['entry']) - float(v['stop']))
        n = time_exit_bars(v['strategy'], s)
        hours = (n or 0) * FRAME_MS.get(frame, 3_600_000) / 3_600_000
        sent_at = datetime.fromtimestamp(v['ts'] / 1000, timezone.utc).strftime('%H:%M')
        line = f"⏱ 按时间出场: {sym} {side} ({v['strategy']}) — 信号发送于 {sent_at} UTC, 已过 ~{hours:g} 根K线, 未触及止盈、也未触及止损."
        if px and risk > 0:
            r = (px - float(v['entry'])) / risk * (1 if side == 'LONG' else -1)
            line += f" 当前价格 ≈ {px:g}, ≈ {r:+.2f}R 相对入场价."
        line += ' 若仓位仍未平, 请按市况手动平仓。'
        if open_syms and sym.upper() in open_syms:
            line += ' (BingX 上该币种已有持仓。)'
        out.append(('PUBLIC_TIMEEXIT:' + sid, line))
    return out


def rank_models(weights, ps, now, s):
    """每周对模型（实时+纸质）进行评级，其中 n >= min_trades + RECOMMENDATIONS（不会自动改变）。"""
    rc = s['ranking']
    first = {}
    for v in (ps.get('paper') or {}).values():
        first[v.get('strategy')] = min(first.get(v.get('strategy'), now), v.get('ts', now))
    rows = []
    for m, o in ((weights or {}).get('models') or {}).items():
        n = o.get('n', 0) or 0
        pf = o.get('pf')
        paper = bool(o.get('paper'))
        rec = None
        if paper:
            if n >= int(s['promote_min_trades']) and pf is not None and pf > float(s['promote_min_pf']):
                rec = '可晋升实盘候选'
            elif n >= int(rc['disable_min_trades']) and pf is not None and pf < float(rc['disable_pf']):
                rec = '建议关闭模拟记账（PF 过低）'
        else:
            if o.get('paused'):
                rec = '已暂停 — 待 PF ≥ ' + f"{float(s['weighting']['unpause_pf']):g} 后再开启"
            elif n >= int(rc['disable_min_trades']) and pf is not None and pf < float(rc['disable_pf']):
                rec = '建议停用'
            elif n >= int(rc['disable_min_trades']) and pf is not None and pf >= float(rc['boost_pf']):
                rec = '保持/可上调优先'
        rows.append({'model': m, 'paper': paper, 'n': n, 'pf': pf, 'total_r': o.get('total_r'), 'wr_pct': o.get('wr_pct'),
                     'age_days': round((now - first[m]) / DAY_MS, 1) if m in first else None, 'recommendation': rec,
                     'ranked': n >= int(rc['min_trades']) and pf is not None})
    rows.sort(key=lambda r: (not r['ranked'], -(r['pf'] or 0), -r['n']))
    return rows


def whatif_lines(wi):
    """假设表：通过/未通过该过滤的交易分别的 n 与 PF（实盘+模拟，已平仓）。"""
    if not wi:
        return []
    out = []
    for name, d in wi.items():
        a, b = d.get('pass') or {}, d.get('fail') or {}
        if not (a.get('n') or b.get('n')):
            continue
        fa = f"n={a['n']}, PF {a['pf']:.2f}" if a.get('n') else 'n=0'
        fb = f"n={b['n']}, PF {b['pf']:.2f}" if b.get('n') else 'n=0'
        out.append(f"• {name}: 通过 {fa} | 未通过 {fb}")
    return (['🔬 假设性过滤（仅注释，不拦截信号）：'] + out) if out else []


def ranking_lines(rows):
    if not rows:
        return []
    out = ['🏆 模型评级（按 PF; 仅建议, 设置不变）：']
    for i, r in enumerate(rows[:12], 1):
        tag = '[模拟]' if r['paper'] else '[实盘]'
        if r['ranked']:
            body = f"PF {r['pf']:.2f} · n={r['n']} · {r['total_r']:+.1f}R"
        else:
            body = f"样本不足（n={r['n']})"
        age = f" · {r['age_days']:g} 天" if r.get('age_days') is not None else ''
        out.append(f"{i}. {r['model']} {tag}: {body}{age}" + (f" → {r['recommendation']}" if r['recommendation'] else ''))
    return out


def dayc_blocked(ps, day_key):
    return ((ps.get('stats', {}).get('days', {}) or {}).get(day_key) or {}).get('blocked') or {}


def majors_state(ps, blocked_today, s, market, now, tier, halted, day_key):
    """LIVE 的“仅限专业”模式-信号：手动（majors_only.manual）或自动 - 在 BTC 冲击后或
    驱动 风控保护 对于当天的 UTC（该标志在 00:00 UTC 之前一直有效）。 ->（签名 | 无，字符集 | 无）。"""
    cfg = s['majors_only']
    syms = {x.split('-')[0].upper() for x in cfg.get('symbols') or []}
    flags = ps.setdefault('majors_flags', {})
    if flags.get('day') != day_key:
        flags.clear(); flags['day'] = day_key
    why = None
    if cfg.get('manual'):
        why = '手册'
    elif cfg.get('auto', True):
        if cfg.get('auto_on_shock', True):
            if btc_shock(market, now, s) or any(str(k).startswith('BTC_SHOCK') for k in blocked_today):
                flags['shock'] = True
        if cfg.get('auto_on_protection', True) and (tier in ('REDUCE', 'STOP') or halted):
            flags['protect'] = True
        why = '汽车：冲击BTC' if flags.get('shock') else ('自动： 风控保护' if flags.get('protect') else None)
    if not why or not syms:
        return None, None
    return f"{', '.join(sorted(syms))} — {why}", syms


def vwap_tags(t, regime, shock, s):
    """注释 VWAP_RANGE_REV_1H：VWAP/σ/ER， 止损 < 2% (stop_below_live_min) 他们会做出什么决定 过滤 比特币（假设）。他们不阻止。"""
    out = {}
    for k in ('vwap_entry', 'sigma', 'deviation_sigma', 'er72', 'stop_pct_actual', 'reward_r', 'stop_below_live_min'):
        if k in t:
            out[k] = t[k]
    side = str(t.get('side', '')).upper()
    blocked = s.get('block_btc_4h_regimes_short' if side == 'SHORT' else 'block_btc_4h_regimes_long') or []
    out['would_block_regime'] = regime in blocked
    out['would_block_shock'] = shock == ('UP' if side == 'SHORT' else 'DOWN')
    out['would_block_filters'] = bool(out['would_block_regime'] or out['would_block_shock'])
    return out


def rs_tags(t, regime, shock, s):
    """注释 RS_LONG_VS_BTC_DOWN_1H：超越 BTC、盈利能力、交易量以及生者会决定什么 过滤 多单(LONG) (what-if; paper-入场 不要阻止）。"""
    out = {k: t[k] for k in ('rs_outperf_pct', 'rs_coin_ret_pct', 'rs_btc_ret_pct', 'rs_vol_ratio', 'rs_btc_regime', 'stop_pct_actual') if k in t}
    blocked = s.get('block_btc_4h_regimes_long') or []
    out['would_block_regime'] = regime in blocked
    out['would_block_shock'] = shock == 'DOWN'
    out['would_block_filters'] = bool(out['would_block_regime'] or out['would_block_shock'])
    return out


def pump_tags(t, regime, shock, s):
    """PUMP_FADE 注释（仅用于假设统计）： 拉升、启动板/高容量标记，以及您将决定什么 过滤 BTC/震荡模式 -
    paper-入场 他们不阻止。"""
    out = {}
    for k in ('pump_gain_pct', 'pump_high', 'pump_low', 'launchpad_high_vol', 'new_listing', 'atr_pct_1h', 'stop_pct_actual',
              'trigger_tf', 'trigger_wick_frac', 'trigger_close_back', 'trigger_vol_ratio', 'trigger_signs', 'pump_target_1r'):
        if k in t:
            out[k] = t[k]
    blocked = s.get('block_btc_4h_regimes_short') or []
    out['would_block_regime'] = regime in blocked
    out['would_block_shock'] = shock == 'UP'
    out['would_block_filters'] = bool(out['would_block_regime'] or out['would_block_shock'])
    return out


def flags_note(row, s, market):
    """旗帜 过滤 对于杂志/假设：冲击 BTC、ATR、4H-过滤 （EMA50/200、RSI、超级趋势）。不阻止任何东西。"""
    out = {}
    try:
        if market:
            step = FRAME_MS[row['frame']]
            out['shock'] = btc_shock(market, row['signal_open_ms'] + step, s) or 'NONE'
            ap = atr_pct(market, row)
            out['atr_flag'] = atr_flag(ap, row.get('frame'), s) or 'OK'
            out.update(filters4h.annotate(row, market, s.get('filters4h')))
    except Exception:
        pass
    return out


def note(row, s, market=None):
    """所有注释 信号：CVD + 资金 + 旗帜 过滤 （没有任何东西被阻止）。"""
    return {**flags_note(row, s, market), **cvd_note(row, s), **funding_note(row, s)}


def ramp_stage(ps_state, s, real_count=None):
    """现场盘点结束——信号 （稳定计数器，不依赖于日志清理）并选择一个阶段。"""
    cfg = s['risk_ramp']
    rs = ps_state.setdefault('ramp', {'closed': 0, 'counted': []})
    counted = set(rs.get('counted', []))
    for sid, v in ps_state['sent'].items():
        if v.get('status') == 'closed' and sid not in counted:
            counted.add(sid)
            rs['closed'] = int(rs.get('closed', 0)) + 1
    rs['counted'] = sorted(counted & set(ps_state['sent']))        # 仅存储实时帖子的 ID
    thr = int(cfg.get('trades_threshold', 10))
    source = 'signals' if real_count is None else 'account'
    if real_count is not None:
        rs['acct_count'] = max(int(rs.get('acct_count', 0) or 0), int(real_count))     # 不透明计数器：如果 BingX 不可用，则进行回退
        base = int(real_count)
    else:                                                      # 帐户历史记录在此版本中不可用 - 请勿回滚
        base = max(int(rs['closed']), int(rs.get('acct_count', 0) or 0))
    count = base + int(cfg.get('offset', 0) or 0)
    forced = cfg.get('force_stage')
    if not cfg.get('enabled', True):
        name = 'full'
    elif forced in ('ramp', 'full'):
        name = forced
    else:
        name = 'ramp' if count < thr else 'full'
    return {'name': name, 'count': max(count, 0), 'threshold': thr, 'forced': forced in ('ramp', 'full'), 'source': source}


def apply_ramp(s, stage):
    """阶段风险×因素设置的副本“起步期”;在完整阶段 - 没有变化。"""
    s = dict(s)
    if stage['name'] != 'ramp':
        return s
    f = float(s['risk_ramp'].get('factor', 0.5))
    s['risk_pct'] = round(float(s['risk_pct']) * f, 4)
    w = dict(s['weighting'])
    for k in ('priority_risk_pct', 'positive_risk_pct', 'nonpositive_risk_pct', 'default_risk_pct_other'):
        w[k] = round(float(w[k]) * f, 4)
    w['default_risk_pct'] = {m: round(float(v) * f, 4) for m, v in w['default_risk_pct'].items()}
    s['weighting'] = w
    exempt = set(s['risk_ramp'].get('exempt_low_priority_models') or [])   # 这些模型没有被坡道切割（它们仍然≤它们的树节）
    s['low_priority_models'] = {m: (round(float(v), 4) if m in exempt else round(float(v) * f, 4))
                                for m, v in (s.get('low_priority_models') or {}).items()}
    return s


def stage_line(stage, s=None):
    cap = f"{float(stage.get('cap', (s or {}).get('risk_pct', 0))):g}%"
    if stage.get('rs') is not None:
        rs = stage['rs_info']
        if rs['fallback']:
            return f"风险阶段 1 (已降级为 {rs['base']:g}%: 回撤 ≥{float((s or {}).get('risk_stages', {}).get('drawdown_step_down_pct', 15)):g}% 峰值)"
        txt = f"风险阶段 {rs['stage']}: 每笔 {rs['base']:g}%, A 级 {rs['a']:g}% (上限 {rs['cap']:g}%)"
        if rs['stepped_down']:
            txt += ' · 已降一档: 较峰值回撤触发'
        elif rs['stage'] == 1 and rs['count_ok'] and not rs['net_positive']:
            txt += ' · 暂不进入阶段 2: ' + ('交易净结果 ≤ 0' if rs['pnl_known'] else '交易结果不可用')
        return txt
    if stage['name'] == 'ramp':
        return f"阶段: 起步期 {stage['count']}/{stage['threshold']}, 风险上限 {cap}"
    tier = ''
    if stage.get('tier') is not None:
        tier = f" · 风险档 {float(stage['tier']):g}%"
        if stage.get('tier_down'):
            tier += ' (已降一档: 较峰值回撤)'
        elif stage.get('tier_peak_known') is False:
            tier += ' (峰值未知 — 最低档)'
    return f"阶段: 全额风险 (≥{stage['threshold']} 笔已平仓), 风险上限 {cap}{tier}"


def frame_of_model(model):
    m = re.search(r'_(15M|30M|1H|4H)(?:_PAPER)?$', model)
    return m.group(1).lower() if m else '1h'


FRAME_MS = {'15m': 900_000, '30m': 1_800_000, '1h': 3_600_000, '4h': 14_400_000}


def time_exit_bars(model, s):
    """多少钱 K线 TF 型号保持原位直至 出场 按时间（如果禁用则无）。"""
    te = s['time_exit']
    if not te.get('enabled', True):
        return None
    if model in (te.get('bars_by_model') or {}):
        return int(te['bars_by_model'][model])
    return int(te['bars'].get(frame_of_model(model), 24))


def apply_time_exit(holds, s):
    """覆盖 paper_journal.HOLDS 公共构建模型的保留期（出场 按时间）。"""
    if not s['time_exit'].get('enabled', True):
        return {}
    applied = {}
    for m in set(s['active_models']) | set(s.get('paper_only_models') or []):
        applied[m] = holds[m] = time_exit_bars(m, s)
    return applied


def atr_pct(market, row):
    """TF 上的 ATR14（怀尔德） 信号 收盘百分比 信号 K线;如果没有足够的数据，则不会。"""
    bars = market.get((row['symbol'], row['frame'])) or []
    idx = next((i for i in range(len(bars) - 1, -1, -1) if bars[i]['t'] == row['signal_open_ms']), None)
    if idx is None or idx < 20:
        return None
    seg = bars[max(0, idx - 150):idx + 1]
    val = None
    for i, b in enumerate(seg):
        prev = seg[i - 1]['c'] if i else b['c']
        tr = max(b['h'] - b['l'], abs(b['h'] - prev), abs(b['l'] - prev))
        val = tr if val is None else (val * 13 + tr) / 14
    close = seg[-1]['c']
    return val / close * 100 if close > 0 and val is not None else None


def atr_flag(pct, frame, s):
    """'低'/'高'/无边界设置。atr_filter.bounds_pct[TF]。"""
    cfg = s['atr_filter']
    if pct is None or not cfg.get('enabled', True) or frame not in cfg['bounds_pct']:
        return None
    lo, hi = cfg['bounds_pct'][frame]
    return 'LOW' if pct < lo else ('HIGH' if pct > hi else None)


def vol_ratio(market, row):
    bars = market.get((row['symbol'], row['frame'])) or []
    idx = next((i for i in range(len(bars) - 1, -1, -1) if bars[i]['t'] == row['signal_open_ms']), None)
    if idx is None or idx < 21:
        return None
    avg = sum(b['v'] for b in bars[idx - 20:idx]) / 20
    return bars[idx]['v'] / avg if avg > 0 else None


def btc_shock(market, signal_close_ms, s):
    """“向下”/“向上”/无。最后收盘 1 小时柱和当前 4 小时（截至收盘）的 BTC 变化 信号."""
    cfg = s['btc_shock']
    if not cfg.get('enabled', True):
        return None
    hour = 3_600_000
    bars = sorted((b for b in (market.get(('BTC', '1h')) or []) if b['t'] + hour <= signal_close_ms),
                  key=lambda b: b['t'])
    if len(bars) < 5 or signal_close_ms - (bars[-1]['t'] + hour) >= 2 * hour:
        return None
    c = [b['c'] for b in bars]
    if min(c[-5:]) <= 0:
        return None
    ch1 = (c[-1] / c[-2] - 1) * 100
    ch4 = (c[-1] / c[-5] - 1) * 100
    h1, h4 = float(cfg['h1_pct']), float(cfg['h4_pct'])
    if ch1 <= -h1 or ch4 <= -h4:
        return 'DOWN'
    if ch1 >= h1 or ch4 >= h4:
        return 'UP'
    return None


def grade_signal(row, regime, o, vr, stop_pct, s):
    """评级 A/B/C。积分：模型+PF（0..4）、BTC模式（0..2）、RR（0..1）、交易量（0..1）、止损 (0..1)."""
    w = s['weighting']
    low = row['strategy'] in (s.get('low_priority_models') or {})
    n, avg, pf = o.get('n', 0) or 0, o.get('avg_r'), o.get('pf')
    ready = n >= int(w['min_trades'])
    if o.get('priority'):
        model_pts = 3.0
    elif ready and (avg or 0) > 0:
        model_pts = 2.5
    elif ready:
        model_pts = 1.0
    else:
        model_pts = 2.0
    if low:
        model_pts = min(model_pts, 1.5)
    if ready and pf is not None:
        model_pts += 1.0 if pf >= 1.5 else (0.5 if pf >= 1.0 else -1.0)
    model_pts = max(0.0, min(4.0, model_pts))
    side = row['side'].upper()
    good = 'DOWNTREND' if side == 'SHORT' else 'UPTREND'
    reg_pts = 2.0 if regime == good else (1.0 if regime == 'RANGE' else 0.0)
    risk = abs(row['reference_close'] - row['stop'])
    rr = abs((row.get('take') or row['reference_close']) - row['reference_close']) / risk if risk else 0.0
    rr_pts = 1.0 if rr >= 2.0 else (0.5 if rr >= 1.5 else 0.0)
    vol_pts = 0.0 if vr is None else (1.0 if vr >= 1.5 else (0.5 if vr >= 1.2 else 0.0))
    stop_pts = 1.0 if 2.0 <= stop_pct <= 6.0 else (0.5 if stop_pct <= 10.0 else 0.0)
    score = round(model_pts + reg_pts + rr_pts + vol_pts + stop_pts, 2)
    g = s['grading']
    grade = 'A' if score >= float(g['a_min']) else ('B' if score >= float(g['b_min']) else 'C')
    return {'grade': grade, 'score': score,
            'parts': {'model': model_pts, 'regime': reg_pts, 'rr': rr_pts, 'volume': vol_pts, 'stop': stop_pts}}


def _prune(book, now, keep_days=45, keep_closed_per_model=60):
    for sid in [k for k, v in book.items() if v.get('ts', 0) < now - keep_days * DAY_MS]:
        del book[sid]
    by_model = {}
    for sid, v in book.items():
        if v.get('status') == 'closed':
            by_model.setdefault(v.get('strategy'), []).append((v.get('closed_ms', 0), sid))
    for items in by_model.values():
        for _, sid in sorted(items)[:-keep_closed_per_model]:
            del book[sid]


def protection_disabled(prot, now_ms):
    """True while now < Protection.disabled_until (ISO, UTC)。解析错误 - 风控保护 保持开启状态。"""
    until = (prot or {}).get('disabled_until')
    if not until:
        return False
    try:
        return now_ms < datetime.fromisoformat(str(until).replace('Z', '+00:00')).timestamp() * 1000
    except ValueError:
        return False


def _utc_key(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime('%Y-%m-%d')


def report_days_due(state, now, s):
    """如果报告应在本次运行中发布，则报告涵盖多少天（否则为 0）。每个 report_every_days UTC 日一次。"""
    if not s.get('daily_report_telegram'):
        return 0
    n = max(int(s.get('report_every_days', 1) or 1), 1)
    day0 = now // DAY_MS * DAY_MS
    if (day0 // DAY_MS) % n:
        return 0
    return 0 if 'PUBLIC_DAILY:' + _utc_key(day0) in state.get('notified', {}) else n


def _cum_update(ps, s):
    """累积R和论文 评分 $ 关闭直播-信号 （没有账户数据；$ = R x 风险% x 本金 从设置）。"""
    cum = ps.setdefault('cum', {'r': 0.0, 'usd': 0.0, 'n': 0, 'ids': [], 'since_ms': None})
    seen = set(cum['ids'])
    for sid, v in ps['sent'].items():
        if v.get('status') == 'closed' and sid not in seen and isinstance(v.get('r'), (int, float)):
            seen.add(sid)
            cum['r'] += v['r']
            cum['usd'] += v['r'] * float(v.get('risk_pct', 0)) / 100 * float(s['deposit_usd'])
            cum['n'] += 1
            cum['since_ms'] = min(cum['since_ms'] or v.get('ts', 0), v.get('ts', 0))
    cum['ids'] = sorted(i for i in seen if i in ps['sent'])
    return cum


def _money(x):
    return f"{'+' if x >= 0 else '−'}${abs(x):.2f}"


def daily_report_text(ps, now, s, summary, stage, acct=None, equity=None, status=None, pf_trades=None):
    """过去 report_every_days 个 UTC 天的简短日报。只发 Telegram（不写入状态/日志；
    状态里只累计 R 与按模拟模型估算的 $，以及风控保护的粗略标志）。"""
    n_days = max(int(s.get('report_every_days', 1) or 1), 1)
    day0 = now // DAY_MS * DAY_MS
    lo = day0 - n_days * DAY_MS
    sent = [v for v in ps['sent'].values() if lo <= v.get('ts', 0) < day0]
    tp = sum(1 for v in sent if v.get('status') == 'closed' and v.get('exit_reason') == 'take')
    sl = sum(1 for v in sent if v.get('status') == 'closed' and v.get('exit_reason') in ('stop', 'both_stop_first'))
    te = sum(1 for v in sent if v.get('status') == 'closed' and v.get('exit_reason') in ('time_exit', 'timeout'))
    opn = sum(1 for v in sent if v.get('status') != 'closed')
    closed = [v for v in ps['sent'].values() if v.get('status') == 'closed' and lo <= v.get('closed_ms', 0) < day0]
    r_per = sum(v['r'] for v in closed)
    cum = _cum_update(ps, s)
    period = '昨日' if n_days == 1 else f'近 {n_days} 天'
    st = status or {}
    head = {'PAUSE': '⛔ 暂停至 00:00 UTC', 'REDUCE': f"🛡 风控保护：风险 ×{float(s['protection'].get('reduce_factor', 0.5)):g}"}.get(
        st.get('state'), '✅ 交易已放行')
    if st.get('protection_off'):
        head += '（日亏损风控保护已临时关闭）'
    if stage['name'] == 'ramp':
        stage_txt = f"起步期 {stage['count']}/{stage['threshold']}" if stage.get('count') is not None else f"起步期（最多 {stage['threshold']} 笔交易）"
    else:
        stage_txt = f"全额风险（≥{stage['threshold']} 笔交易）"
    max_risk = float(stage.get('cap', s['risk_pct'])) * (float(s['protection'].get('reduce_factor', 0.5)) if st.get('state') == 'REDUCE' else 1.0)
    n_live = len(s['active_models'])
    paused = st.get('paused', 0)
    lines = [head,
             f"最大风险 {max_risk:g}% · 阶段：{stage_txt} · 仅A级：{'开' if s.get('only_a_signals') else '关'} · "
             f"实盘模型 {n_live - paused} 个" + (f"（共 {n_live} 个，暂停 {paused} 个）" if paused else ''),
             *([f"🎯 仅主流币：{st['majors']}"] if st.get('majors') else []),
             f"📅 日报 {_utc_key(lo)}" + ('' if n_days == 1 else f" — {_utc_key(day0 - DAY_MS)}") + " (UTC)",
             f"{period}信号：{len(sent)} · 止盈 {tp} · 止损 {sl} · 超时 {te} · 持仓中 {opn}"]
    if acct and acct.get('pnl_prev') is not None:
        money = f"BingX: {_money(acct['pnl_prev'])} {period}"
        if acct.get('pnl_since') is not None:
            money += f", {_money(acct['pnl_since'])} 自 {s['account'].get('count_trades_since', '启动')} 起"
    else:
        money = (f"按信号估算：{_money(sum(v['r'] * float(v.get('risk_pct', 0)) / 100 * float(s['deposit_usd']) for v in closed))} "
                 f"{period}, 累计 {_money(cum['usd'])}")
    lines.append(f"实盘已平仓结果：{r_per:+.2f}R {period}, 累计 {cum['r']:+.2f}R (n={cum['n']}) · {money}")
    if equity:
        lines.append(f"BingX 余额：${float(equity):.2f}")
    models = [(m, st) for m, st in ((summary.get('live_sent') or {}).get('by_model') or {}).items() if st['n']]
    if models:
        best = max(models, key=lambda kv: kv[1]['total_r'])
        worst = min(models, key=lambda kv: kv[1]['total_r'])
        f = lambda kv: f"{kv[0]} n={kv[1]['n']}, {kv[1]['total_r']:+.1f}R, PF {kv[1]['pf']:.2f}"
        lines.append(f"最佳实盘模型：{f(best)}" + ('' if len(models) < 2 else f" · 最差：{f(worst)}"))
    else:
        lines.append('实盘模型：暂无已平仓交易')
    days = [ps['stats'].get('days', {}).get(_utc_key(lo + i * DAY_MS), {}) for i in range(n_days)]
    reduced = sum(d.get('risk_reduced', 0) for d in days)
    stopped = any(d.get('protect_stop') for d in days)
    lim = sum((d.get('blocked') or {}).get('DAILY_LOSS_LIMIT', 0) for d in days)
    prot = []
    if reduced:
        prot.append(f"风险 ×{float(s['protection'].get('reduce_factor', 0.5)):g}，影响 {reduced} 个信号")
    if stopped:
        prot.append('信号暂停 (−' + f"{float(s['protection']['stop_at_pct']):g}%)")
    if lim:
        prot.append('日亏损限额 −' + f"{float(s['daily_loss_limit_pct']):g}%")
    lines.append('风控保护：' + ('; '.join(prot) if prot else '未触发'))
    if acct and (pf_trades is not None or acct.get('positions') is not None):
        lines.append(portfolio.section(acct.get('positions'), pf_trades or [], now))
    pm = [(m, o['all']) for m, o in (summary.get('paper_only') or {}).items() if o['all']['n']]
    pm.sort(key=lambda kv: -kv[1]['total_r'])
    if pm:
        lines.append('模拟盘 Top3：' + ' · '.join(f"{m} {o['total_r']:+.1f}R (n={o['n']})" for m, o in pm[:3]))
    return '\n'.join(lines)


def prepare(root, paper, lab, state, market, now, contracts_payload=None, settings=None):
    """返回（通知、报告）。 telegram() 的通知 = [(key, text)]。"""
    s = settings or load_settings(root)
    s = dict(s)
    for k in NESTED:
        s[k] = _deep(DEFAULTS[k], s.get(k) or {})
    active = set(s['active_models'])
    paper_only = set(s.get('paper_only_models') or []) - active      # 住有 优先 纸上
    low_priority = dict(s.get('low_priority_models') or {})
    ps = state.setdefault('public_signals', {})
    for k, d in (('sent', {}), ('virtual', {}), ('paper', {}), ('skip_log', []), ('seen_skips', {}),
                 ('stats', {'days': {}})):
        ps.setdefault(k, d)
    contracts = contract_map(contracts_payload) if contracts_payload else {}
    index = _trade_index(paper, lab)
    day0 = now // DAY_MS * DAY_MS
    day_dt = datetime.fromtimestamp(day0 / 1000, timezone.utc)
    day_key = day_dt.strftime('%Y-%m-%d')
    dayc = ps['stats'].setdefault('days', {}).setdefault(day_key, {})
    dayc.setdefault('blocked', {}); dayc.setdefault('sent_by_model', {}); dayc.setdefault('sent_by_grade', {})
    dayc.setdefault('not_sent_by_grade', {})
    send_grades = {'A'} if s.get('only_a_signals') else {'A', 'B'}
    bcfg = s.get('b_short_transition') or {}
    if not s['grading'].get('enabled', True):
        send_grades = {'A', 'B', 'C'}

    # 1) 所有监测结果 信号 （已发送模型和“虚拟”模型暂停）
    update_outcomes(ps['sent'], index, now, market, s)
    update_outcomes(ps['virtual'], index, now, market, s)
    update_outcomes(ps['paper'], index, now, market, s)
    acct = ACCOUNT if (ACCOUNT and ACCOUNT.get('ok')) else None
    stage = ramp_stage(ps, s, acct.get('closed_trades') if acct else None)
    rscfg = s.get('risk_stages') or {}
    rs_on = bool(rscfg.get('enabled'))
    if not rs_on:
        s = apply_ramp(s, stage)                     # 那么到处都存在有效的阶段风险
    stage['cap'] = float(s['risk_pct'])
    deposit_public = s['deposit_usd']                # 只有设置会转到公共文件，而不是 权益 账户
    equity = acct.get('equity') if acct else None
    # 风险等级从 权益 （仅限完整阶段；峰值 - 来自 BingX 收入历史记录的内存中，不进入文件/状态）
    cap_public = stage['cap']
    etcfg = s.get('equity_tiers') or {}
    so_cfg = signal_only_cfg(s)
    so_on = bool(so_cfg.get('enabled', True))
    so_matched = signal_trades(ps, acct, s) if so_on else None
    so_base = float(s['deposit_usd'])
    if so_on and so_matched is not None:
        _since = bingx_account.parse_date_ms((s.get('account') or {}).get('count_trades_since', ''))
        _net, _eq_sig, _pk_sig = signal_only_drawdown(so_matched, _since, so_base)
    eq_tier = equity_tier(etcfg, equity, acct.get('peak_equity') if acct else None) if stage['name'] != 'ramp' else None
    if so_on and eq_tier is not None:                # 步骤 权益：舞台本身 - 根据 权益, 降级为 回撤 - 仅适用于交易 信号
        eq_tier = equity_tier(etcfg, equity, equity)           # peak = equity → 回撤 没有帐户
        if so_matched is not None and eq_tier is not None and _pk_sig > 0 \
                and (_pk_sig - _eq_sig) / _pk_sig * 100 >= float(etcfg.get('drawdown_step_down_pct', 15.0)):
            risks_ = [float(x) for x in etcfg.get('risk_pct', [2.0, 2.5, 3.0])]
            k_ = risks_.index(eq_tier['risk']) if eq_tier['risk'] in risks_ else 0
            if k_ > 0:
                eq_tier = dict(eq_tier, risk=risks_[k_ - 1], stepped_down=True)
    tier_factor = (eq_tier['risk'] / float(s['risk_pct'])) if (eq_tier and float(s['risk_pct']) > 0) else 1.0
    hard_cap = float(etcfg.get('hard_cap_pct', 3.0)) if etcfg.get('enabled') else None
    if eq_tier:
        stage['tier'] = eq_tier['risk']
        stage['tier_down'] = eq_tier['stepped_down']
        stage['tier_peak_known'] = eq_tier['peak_known']
        stage['cap'] = round(min(float(stage['cap']) * tier_factor, hard_cap or 1e9), 4)
    rs_stage = None
    if rs_on:
        if so_on:
            # 净损益和回撤- 仅适用于与已发送交易一致的交易 信号;没有交易记录 -
            # 扫描仪自己对发送项目的统计 信号 （手动交易无效）
            if so_matched is not None:
                _np, _e, _p = _net, _eq_sig, _pk_sig
            else:
                _np = sum(float(v['r']) * float(v.get('risk_pct', s['risk_pct'])) for v in ps['sent'].values()
                          if v.get('status') == 'closed' and isinstance(v.get('r'), (int, float)))
                _e = _p = None
            rs_stage = risk_stage_choice(rscfg, stage.get('count'), _np, _e, _p)
        else:
            rs_stage = risk_stage_choice(rscfg, stage.get('count'), acct.get('net_pnl_since') if acct else None,
                                         equity, acct.get('peak_equity') if acct else None)
        hard_cap = rs_stage['cap']
        stage['cap'] = rs_stage['base']
        stage['rs'] = rs_stage['stage']
        stage['rs_info'] = rs_stage
    prot_over = None
    if rs_on and rscfg.get('protection_scaled', True):
        key = 'protection_fallback' if rs_stage['fallback'] else ('protection_stage2' if rs_stage['stage'] == 2 else 'protection_stage1')
        prot_over = rscfg.get(key) or None
    if equity:
        s = dict(s, deposit_usd=round(float(equity), 2))       # 实际头寸大小 权益
    open_syms = (acct.get('open_symbols') if acct else None) or set()

    # 1b) 纯纸质模型：我们考虑每一个注册的模型 信号 （没有 过滤 比特币模式；保存模式）
    #     我们不通过 Telegram 发送，我们不会用完插槽或每日限额
    for source in (paper, lab):
        for t in (source or {}).get('trades', []):
            if (isinstance(t, dict) and t.get('strategy') in paper_only and t.get('id') not in ps['paper']
                    and t.get('status') in ('pending', 'open', 'closed')):
                step_ms = {'15m': 900_000, '30m': 1_800_000, '1h': 3_600_000, '4h': 14_400_000}.get(t.get('frame'))
                if not step_ms:
                    continue
                try:
                    reg = btc_regime(market, t['signal_open_ms'] + step_ms)
                    sp = abs(t['stop'] - t['reference_close']) / t['reference_close'] * 100
                except (KeyError, TypeError, ZeroDivisionError):
                    continue
                shock = btc_shock(market, t['signal_open_ms'] + step_ms, s)
                ap = atr_pct(market, t)
                ps['paper'][t['id']] = {'ts': now, 'strategy': t['strategy'], 'symbol': t['symbol'],
                                        'side': t.get('side'), 'regime': reg, 'stop_pct': round(sp, 3),
                                        'shock': shock or 'NONE', 'atr_pct': round(ap, 3) if ap is not None else None,
                                        'atr_flag': atr_flag(ap, t.get('frame'), s) or 'OK',
                                        'signal_open_ms': t['signal_open_ms'], 'paper_only': True}
                ps['paper'][t['id']].update(note(t, s, market))
                if t.get('strategy') == 'PUMP_FADE_SHORT_15M_1H':
                    ps['paper'][t['id']].update(pump_tags(t, reg, shock, s))
                elif t.get('strategy') == 'VWAP_RANGE_REV_1H':
                    ps['paper'][t['id']].update(vwap_tags(t, reg, shock, s))
                elif t.get('strategy') == 'RS_LONG_VS_BTC_DOWN_1H':
                    ps['paper'][t['id']].update(rs_tags(t, reg, shock, s))
    update_outcomes(ps['paper'], index, now, market, s)

    # 2) 每天一次 UTC（首次在 00:00 UTC 之后开始）- 重新计算权重
    sig = json.dumps([s['weighting'], s['risk_pct'], sorted(active), sorted(paper_only), s.get('low_priority_models'),
                      s.get('promote_min_trades'), s.get('promote_min_pf'), s.get('block_btc_4h_regimes_long'),
                      s['grading'], s['atr_filter'], s['btc_shock'], stage['name']],
                     sort_keys=True)
    old = ps.get('weights') or {}
    if s['weighting'].get('enabled', True):
        prev = old.get('models')
        if old.get('day') != day_key or old.get('settings_sig') != sig:
            results = {}
            for book in (ps.get('sent', {}), ps.get('virtual', {}), ps.get('paper', {})):
                for v in book.values():
                    if v.get('status') == 'closed':
                        results.setdefault(v.get('strategy'), []).append(
                            {'r': v['r'], 'closed_ms': v['closed_ms'], 'regime': v.get('regime'),
                             'shock': v.get('shock'), 'atr_flag': v.get('atr_flag')})
            ps['weights'] = {'day': day_key, 'computed_ms': now, 'settings_sig': sig,
                             'models': compute_weights(sorted(active), results, prev, now, s,
                                                       paper_models=sorted(paper_only))}
        # 该模型再次提供更大的盖子（例如，排除在坡道之外）：保留了减轻的重量
        # 不应将其保持在当前默认值以下（每次运行都会进行检查，无需等待重新计算）
        models = (ps.get('weights') or {}).get('models')
        if models:
            for m in low_priority:
                o = models.get(m)
                if o and not o.get('paused') and float(o.get('risk_pct', 0)) < default_risk(m, s):
                    models[m] = dict(o, risk_pct=default_risk(m, s))
    weights = ps.get('weights')
    _cum_update(ps, s)

    sent_today = [sid for sid, v in ps['sent'].items() if v.get('ts', 0) >= day0]
    day_r, day_pct, day_closed = realized_today(ps['sent'], now, s['risk_pct'])
    acct_day = bool(acct and acct.get('pnl_today') is not None)
    sig_day = False                                  # 仅针对发送的交易计算当天的结果 信号
    if so_on and acct_day:
        base = (float(equity) - acct['pnl_today']) if equity else float(s['deposit_usd'])
        base = base if base > 0 else float(s['deposit_usd'])
        if so_matched is not None:
            day_pct = signal_only_day_pct(so_matched, now, base)
        # 否则，day_pct 仍然是扫描仪自己的发送计数 信号 (realized_today)
        sig_day = True
    elif acct_day:                                   # 当日实际盈亏（已实现 + 佣金 + 未实现）
        base = (float(equity) - acct['pnl_today']) if equity else float(s['deposit_usd'])
        day_pct = acct['pnl_today'] / (base if base > 0 else float(s['deposit_usd'])) * 100
    halted = day_pct <= -float((prot_over or {}).get('halt_at_pct', s['daily_loss_limit_pct']))
    prot = dict(s['protection'], **{k: v for k, v in (prot_over or {}).items() if k in ('reduce_at_pct', 'stop_at_pct')})
    tier = None
    protection_off = protection_disabled(prot, now)
    if protection_off:
        halted = False                                # 临时覆盖：无 止损 按每日损失计算
    elif prot.get('enabled', True):
        if day_pct <= -float(prot['stop_at_pct']):
            tier = 'STOP'
        elif day_pct <= -float(prot['reduce_at_pct']):
            tier = 'REDUCE'
    protect_factor = float(prot.get('reduce_factor', 0.5)) if tier == 'REDUCE' else None
    streak = streak_info(ps, acct, dict(s, protection=prot), now, day_pct, tier, halted, _early_pf(ps, acct, s))
    block_adds = bool(tier or halted or day_pct <= -float(prot.get('reduce_at_pct', 2.0) if prot_over else s['pyramiding'].get('no_adds_day_pct', 2.0)))
    majors_label, majors_set = majors_state(ps, dayc_blocked(ps, day_key), s, market, now, tier, halted, day_key)
    notifications, skips = [], []
    try:
        notifications.extend(exit_alerts(ps, market, now, s, block_adds, open_syms))
    except Exception as e:
        print('PUBLIC exit alerts failed:', type(e).__name__)
    if s.get('time_exit_alert', True):
        notifications.extend(time_exit_alerts(ps, market, now, s, open_syms))
    account_notes = ACCOUNT if ACCOUNT is not None else None
    if account_notes is not None and (not account_notes.get('ok') or account_notes.get('reason')) \
            and s['account'].get('notify_unavailable', True) and account_notes.get('reason') != 'disabled' \
            and 'PUBLIC_ACCOUNT:' + day_key not in state.get('notified', {}):
        why = account_notes.get('reason') or '未知'
        notifications.append(('PUBLIC_ACCOUNT:' + day_key,
                              f"BingX 只读账户: {'不可用' if not account_notes.get('ok') else '部分不可用'} ({why})。"
                              '将继续照常运行（本金取设置值，按模拟记账）。'))

    def skip(row, reason):
        sid = row['id']
        if sid in ps['seen_skips']:
            return
        ps['seen_skips'][sid] = now
        bump(dayc['blocked'], reason_key(reason))
        entry = {'id': sid, 'strategy': row['strategy'], 'reason': reason, 'ts': now}
        ps['skip_log'].append(entry)
        skips.append(entry)
        print(f"PUBLIC SKIP {sid}: {reason}")

    candidates = []
    for source in (paper, lab):
        for t in (source or {}).get('trades', []):
            if (isinstance(t, dict) and t.get('strategy') in active and t.get('status') == 'pending'
                    and t.get('id') not in ps['sent'] and t.get('id') not in ps['virtual']
                    and now < t.get('earliest_entry_ms', 0)
                    and t.get('registered_at_ms', 0) >= now - 3 * 3_600_000):
                candidates.append(t)
    candidates.sort(key=lambda t: (t.get('registered_at_ms', 0), t['id']))

    # 3）静态 过滤：BTC 4H模式，BTC震荡，ATR，最小值 止损;然后 评级
    eligible = []
    for row in candidates:
        if row['id'] in ps['seen_skips']:
            continue
        if halted:
            skip(row, 'DAILY_LOSS_LIMIT' if acct_day else f'DAILY_LOSS_LIMIT_{day_pct:.1f}PCT'); continue
        if tier == 'STOP':
            skip(row, 'PROTECTION_STOP'); continue
        if open_syms and row['symbol'].upper() in open_syms:
            bump(dayc['blocked'], 'ACCOUNT_POSITION_OPEN')       # 日志中没有 ID/符号：用户位置是私有的
            continue
        side = row['side'].upper()
        step = FRAME_MS[row['frame']]
        regime = btc_regime(market, row['signal_open_ms'] + step)
        blocked = s['block_btc_4h_regimes_short' if side == 'SHORT' else 'block_btc_4h_regimes_long']
        if regime in blocked:
            skip(row, f'BTC_4H_{regime}_{side}'); continue
        shock = btc_shock(market, row['signal_open_ms'] + step, s)
        if (shock == 'DOWN' and side == 'LONG') or (shock == 'UP' and side == 'SHORT'):
            skip(row, f'BTC_SHOCK_{shock}_{side}'); continue
        if majors_set is not None and row['strategy'] in active and row['symbol'].upper() not in majors_set:
            skip(row, 'MAJORS_ONLY'); continue
        ap = atr_pct(market, row)
        flag = atr_flag(ap, row['frame'], s)
        if flag:
            skip(row, f'ATR_{ap:.2f}PCT_{"BELOW_MIN" if flag == "LOW" else "ABOVE_MAX"}'); continue
        if (s['funding_filter'].get('enforce_live') and row['strategy'] in active
                and funding_note(row, s).get('funding_pass') == 'FAIL'):
            skip(row, f'FUNDING_FAIL_{side}'); continue
        stop_pct = abs(row['stop'] - row['reference_close']) / row['reference_close'] * 100
        if stop_pct < float(s['min_stop_pct']):
            skip(row, f"STOP_{stop_pct:.2f}PCT_BELOW_{s['min_stop_pct']:g}PCT"); continue
        o = model_weight(weights, row['strategy'], s)
        g = grade_signal(row, regime, o, vol_ratio(market, row), stop_pct, s)
        eligible.append((row, regime, g))

    # 4）发送顺序：原型号在前low_priority；然后 评级 A、然后模型权重
    def rank(item):
        o = model_weight(weights, item[0]['strategy'], s)
        return (item[0]['strategy'] in low_priority, item[2]['grade'], not o.get('priority'),
                -float(o.get('risk_pct', 0)), -(o.get('avg_r') or 0.0), -item[2]['score'],
                item[0].get('registered_at_ms', 0), item[0]['id'])
    eligible.sort(key=rank)

    n_today = len(sent_today)
    n_low_today = sum(1 for sid in sent_today if ps['sent'][sid].get('strategy') in low_priority)
    for row, regime, g in eligible:
        o = model_weight(weights, row['strategy'], s)
        if _has_open_duplicate((ps['sent'], ps['virtual']), index, row, now):
            skip(row, 'DUPLICATE_OPEN_TRADE_SAME_SYMBOL_MODEL'); continue
        if o.get('paused'):
            ps['virtual'][row['id']] = {'ts': now, 'strategy': row['strategy'], 'symbol': row['symbol'],
                                        'risk_pct': 0.0, 'virtual': True, 'grade': g['grade'], 'score': g['score'],
                                        'why': 'paused', **note(row, s, market)}
            skip(row, 'MODEL_PAUSED_PAPER_TRACKED_ONLY'); continue
        b_exc = bool(g['grade'] == 'B' and 'B' not in send_grades and bcfg.get('enabled', True)
                     and row['side'].upper() == 'SHORT' and regime in (bcfg.get('regimes') or []))
        if g['grade'] not in send_grades and not b_exc:
            ps['virtual'][row['id']] = {'ts': now, 'strategy': row['strategy'], 'symbol': row['symbol'],
                                        'risk_pct': 0.0, 'virtual': True, 'grade': g['grade'], 'score': g['score'],
                                        'why': 'grade', **note(row, s, market)}
            bump(dayc['not_sent_by_grade'], g['grade'])
            skip(row, f"GRADE_{g['grade']}_NOT_SENT_PAPER_TRACKED"); continue
        if n_today >= int(s['max_signals_per_day']):
            skip(row, f"MAX_SIGNALS_PER_DAY_{s['max_signals_per_day']}"); continue
        if row['strategy'] in low_priority and n_low_today >= int(s.get('low_priority_max_per_day', 2)):
            skip(row, f"LOW_PRIORITY_SLOTS_RESERVED_{int(s.get('low_priority_max_per_day', 2))}"); continue
        if rs_stage:
            risk = (rs_stage['a'] if g['grade'] == 'A' else rs_stage['base']) * (protect_factor or 1.0)
        else:
            risk = float(o.get('risk_pct', s['risk_pct'])) * (protect_factor or 1.0)
        if eq_tier and row['strategy'] not in low_priority and not b_exc:
            risk *= tier_factor                      # 步骤 权益：权重缩放为risk_pct (2% → 2.5% / 3%)
        efr = None if rs_stage else early_full_risk(s.get('early_full_risk'), row['strategy'], g['grade'], stage)
        if efr:
            risk = max(risk, efr * (protect_factor or 1.0))
        boosted = bool(streak['active'] and not protect_factor)
        if boosted:
            risk = boosted_risk(risk, s['streak_boost'], cap=(hard_cap if (eq_tier or rs_stage) else None))
        if row['strategy'] in low_priority:          # 低优先级现场模特：永远不会超过上限（包括系列奖金之后）
            risk = min(risk, float(low_priority[row['strategy']]), float(s['low_priority_models'].get(row['strategy'], 1e9)))
        lev_max = leverage_max(s, g['grade'])
        if row['strategy'] in low_priority:          # 低优先级实时模型： 杠杆 不高于 5×（即使有 评级 A)
            lev_max = min(lev_max, float(s.get('low_priority_max_leverage', 5)))
        if b_exc:                                    # B-空单(SHORT) 过渡中：风险 ≤ 上限（提升后/风控保护), 杠杆 ≤ max_leverage
            risk = min(risk, float(bcfg.get('risk_cap_pct', 1.0)))
            lev_max = min(lev_max, float(bcfg.get('max_leverage', 5)))
        if hard_cap:
            risk = min(risk, hard_cap)               # 每笔交易严格的风险上限（包括系列奖金）
        risk = round(risk, 4)
        rs = dict(s, risk_pct=risk, max_leverage=lev_max, _symbol=row['symbol'])
        sizing = size_position(row['reference_close'], row['stop'], row['side'].upper(), rs,
                               contracts.get(row['symbol']))
        lim = None
        if not sizing.get('skip'):
            try:
                lim = limit_entry(row, s, market.get((row['symbol'], row['frame'])) if isinstance(market, dict) else None)
            except Exception:
                lim = None
            if lim:
                lsz = size_position(lim['price'], row['stop'], row['side'].upper(), dict(rs, _maker_entry_pct=lim['maker_pct']),
                                    contracts.get(row['symbol']))
                if lsz.get('skip'):
                    lim = None
                else:
                    lim['market'] = sizing           # “市场上”的后备选项（止盈)
                    sizing = lsz
        if sizing.get('skip'):
            skip(row, sizing['skip']); continue
        fl = note(row, s, market)
        eq_usd = float(equity) if equity else float(s['deposit_usd'])
        exit_lines, pyr_plan = exit_plan_lines(row, sizing, g['grade'], rs, stage['name'], eq_usd)
        notifications.append(('PUBLIC_SIGNAL:' + row['id'],
                              format_message(row, sizing, regime, rs, priority=bool(o.get('priority')),
                                             grade=g if s['grading'].get('enabled', True) else None,
                                             time_exit=time_exit_bars(row['strategy'], s), stage=stage,
                                             equity=equity, protect=protect_factor, flags=fl,
                                             majors=majors_label, exit_lines=exit_lines,
                                             streak=(streak['n'], risk) if boosted else None,
                                             b_tag=({'regime': regime, 'risk': risk, 'lev': lev_max} if b_exc else None),
                                             limit=lim, early=efr)))
        ps['sent'][row['id']] = {'ts': now, 'strategy': row['strategy'], 'symbol': row['symbol'],
                                 'risk_pct': round(sizing['real_risk_pct'], 4),
                                 **({} if equity else {'notional': round(sizing['notional'], 2)}),
                                 'grade': g['grade'], 'score': g['score'], 'side': side, 'entry': row['reference_close'],
                                 'stop': row['stop'], 'regime': regime, 'sig_ms': row['signal_open_ms'],
                                 'stage': stage['name'], 'take': row.get('take'),
                                 **({'pyr_plan': pyr_plan} if pyr_plan else {}),
                                 **({'streak': streak['n']} if boosted else {}),
                                 **({'b_transition': True} if b_exc else {}), **fl}
        if protect_factor:
            bump(dayc, 'risk_reduced')
        bump(dayc, 'sent'); bump(dayc['sent_by_model'], row['strategy']); bump(dayc['sent_by_grade'], g['grade'])
        if b_exc:
            bump(dayc, 'sent_b_transition')
        n_today += 1
        if row['strategy'] in low_priority:
            n_low_today += 1
    stop_key = 'PUBLIC_PROTECT_STOP:' + day_key
    halt_key = 'PUBLIC_HALT:' + day_key
    if tier == 'STOP':
        dayc['protect_stop'] = True
    # 一站式通知：当跨越 −stop_at ... 或（回退限制 −6.7%）限制消息时
    reduce_key = 'PUBLIC_PROTECT_REDUCE:' + day_key
    if tier == 'REDUCE' and reduce_key not in state.get('notified', {}):
        notifications.append((reduce_key,
            (f"🛡 风控保护: 扫描器信号当日 (UTC) 结果 {day_pct:+.1f}% " if sig_day else f"🛡 风控保护: BingX 账户近 24h (UTC) 结果 {day_pct:+.1f}% " if acct_day else
             f"🛡 风控保护: 已发送信号的模拟结果, 当日 (UTC) {day_r:+.2f}R ≈ {day_pct:+.1f}% 本金 ")
            + f"(阈值 −{float(prot['reduce_at_pct']):g}%)。后续信号风险 ×{protect_factor:g}, 至 UTC 00:00。"))
    if tier == 'STOP' and not halted and stop_key not in state.get('notified', {}) \
            and halt_key not in state.get('notified', {}):
        notifications.append((stop_key,
            (f"⛔ 暂停至 00:00 UTC: 扫描器信号当日 (UTC) 结果 {day_pct:+.1f}% " if sig_day else f"⛔ 暂停至 00:00 UTC: BingX 账户当日 (UTC) 结果 {day_pct:+.1f}% " if acct_day else
             f"⛔ 暂停至 00:00 UTC: 已发送信号的模拟结果, 当日 (UTC) {day_r:+.2f}R ≈ {day_pct:+.1f}% 本金 ")
            + f"(阈值 −{float(prot['stop_at_pct']):g}%)。新信号将在下一 UTC 日恢复发送。"))
    if halted and halt_key not in state.get('notified', {}) and stop_key not in state.get('notified', {}):
        notifications.append((halt_key,
            (f"⛔ 日亏损限额触发: 扫描器信号当日 (UTC) 结果 {day_pct:+.1f}% "
             f"(限额 −{s['daily_loss_limit_pct']:g}%)。" if sig_day else
             f"⛔ 日亏损限额触发: BingX 账户当日 (UTC) 结果 {day_pct:+.1f}% "
             f"(限额 −{s['daily_loss_limit_pct']:g}%)。" if acct_day else
             f"⛔ 日亏损限额触发: 已发送信号的模拟结果, 当日 (UTC) "
             f"{day_r:+.2f}R ≈ {day_pct:+.1f}% 本金 (限额 −{s['daily_loss_limit_pct']:g}%)。") +
            '新信号将在下一 UTC 日恢复发送。'))
    cap_key = 'PUBLIC_CAP:' + day_key
    if n_today >= int(s['max_signals_per_day']) and cap_key not in state.get('notified', {}):
        notifications.append((cap_key,
            f"🧱 每日信号限额: 今日已发 {n_today}/{int(s['max_signals_per_day'])} 个 (UTC)。"
            '新信号将在下一 UTC 日恢复发送。'))
    # 5）统计：每日档案+滚动汇总（州分行），然后每周/每日汇总
    _prune(ps['sent'], now); _prune(ps['virtual'], now); _prune(ps['paper'], now)
    summary = build_summary(ps, now, weights)
    summary['momentum_ls'] = momentum_ls.summary(state, s['momentum_ls'])
    if s['ranking'].get('enabled', True):
        summary['ranking'] = rank_models(weights, ps, now, s)
    summary['exit_modes'] = exit_modes_summary(ps)
    if s['promotion'].get('enabled', True):
        summary['promotion'] = promotion_candidates(ps, now, s)
    try:
        notifications.extend(promotion_alert.evaluate(ps, s, now))
    except Exception as e:
        print('PUBLIC promotion alert failed:', type(e).__name__)
    _n_loss, _fc = failure_counts(ps, now)
    summary['loss_reasons'] = {'losses': _n_loss, 'counts': _fc}
    daily = build_daily(ps, day_key, day0)
    write_stats(root, day_key, daily, summary, keep_days=int(s.get('stats_keep_days', 90)))
    iso = day_dt.isocalendar()
    week_key = f'PUBLIC_WEEKLY:{iso[0]}-W{iso[1]:02d}'
    if (s['weighting'].get('weekly_summary', True) and s['weighting'].get('enabled', True) and day_dt.weekday() == 0
            and weights and week_key not in state.get('notified', {})):
        notifications.append((week_key, weekly_summary_text(weights, summary, stage_line(stage, s) + (f"\nBingX 余额：${float(equity):.2f}" if equity else ''))))
    prev_dt = datetime.fromtimestamp((day0 - DAY_MS) / 1000, timezone.utc)
    prev_key = prev_dt.strftime('%Y-%m-%d')
    daily_key = 'PUBLIC_DAILY:' + day_key
    # BingX 投资组合：真实交易 <-> 已发送 信号 （内存中；内存中 - 仅 Telegram）
    pf_trades = None
    acfg = s['account']
    if acct and acct.get('trades') is not None and acfg.get('portfolio', True):
        try:
            pf_trades = portfolio.match(acct['trades'], portfolio.signal_view(ps['sent']),
                                        window_ms=int(float(acfg.get('match_window_hours', 2)) * 3_600_000),
                                        price_tol=float(acfg.get('match_price_tol_pct', 1.0)) / 100)
            fresh, ps['pf_seen'] = portfolio.new_closures(pf_trades, ps.get('pf_seen'), now,
                                                          int(float(acfg.get('close_notice_window_hours', 3)) * 3_600_000))
            if acfg.get('notify_close', True):
                for tr in fresh:                           # PRIVATE 前缀： — 扫描仪不会在状态中写入密钥（和时间）
                    notifications.append(('PRIVATE:PFCLOSE:' + tr['hid'][:10], portfolio.close_text(tr)))
        except Exception as e:
            pf_trades = None
            print('PUBLIC portfolio failed:', type(e).__name__)
    try:
        notifications.extend(review_notes(ps, market, now, s, pf_trades))
    except Exception as e:
        print('PUBLIC review failed:', type(e).__name__)
    report_status = {'state': 'PAUSE' if (halted or tier == 'STOP') else ('REDUCE' if tier == 'REDUCE' else 'OK'),
                     'protection_off': protection_off, 'majors': majors_label,
                     'paused': sum(1 for m in s['active_models'] if ((weights or {}).get('models', {}).get(m) or {}).get('paused'))}
    if report_days_due(state, now, s):
        try:
            notifications.append((daily_key, daily_report_text(ps, now, s, summary, stage, acct, equity, status=report_status,
                                                                    pf_trades=pf_trades)))
        except Exception as e:                        # 报告不应破坏输出 信号
            print('PUBLIC daily report failed:', type(e).__name__)
    # 清洁
    cutoff = now - 3 * DAY_MS
    ps['seen_skips'] = {k: v for k, v in ps['seen_skips'].items() if v >= cutoff}
    keep_days = sorted(ps['stats']['days'])[-int(s.get('stats_keep_days', 90)):]
    ps['stats']['days'] = {k: ps['stats']['days'][k] for k in keep_days}
    ps['skip_log'] = ps['skip_log'][-300:]
    report = {'generated_ms': now, 'active_models': sorted(active), 'paper_only_models': sorted(paper_only),
              'settings': dict({k: s[k] for k in DEFAULTS if k not in ('active_models',)}, deposit_usd=deposit_public),
              'weights': weights,
              'signals_this_run': len([n for n in notifications if n[0].startswith('PUBLIC_SIGNAL:')]),
              'signals_sent_today_utc': n_today, 'day_realized_r': round(day_r, 3),
              'day_closed_trades': day_closed, 'day_result_pct_of_deposit': None if acct_day else round(day_pct, 2),
              'halted': halted, 'protection_tier': None if acct_day else tier, 'skips_this_run': skips, 'live_orders': False,
              'cvd': CVD_PROVIDER.summary() if CVD_PROVIDER else None,
              'funding': {'symbols': len(FUNDING or {}), 'enforce_live': bool(s['funding_filter'].get('enforce_live'))},
              'risk_stage': {k: v for k, v in dict(stage, cap=cap_public, **({'count': None} if stage.get('source') == 'account' else {})).items()
                             if not k.startswith('tier') and k not in ('rs', 'rs_info')},
              'account': {'used': bool(acct), 'equity_sizing': bool(equity), 'positions_filter': bool(open_syms is not None and acct and acct.get('open_symbols') is not None),
                          'daily_pnl': acct_day, 'ramp_source': stage.get('source')}}
    try:
        dest = Path(root) / 'public_signals_latest.json'
        tmp = dest.with_suffix('.tmp')
        tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        tmp.replace(dest)
    except OSError:
        pass
    return notifications, report
