"""Auditable strategy tournament on realized, comparable PAPER trades.

Research only. No model fitting, signals or execution.
"""
from collections import defaultdict
from math import sqrt

VERSION = "STRATEGY_TOURNAMENT_V1"

def score_trades(trades, min_closed=30):
    """Trades: {strategy, realized_r, closed_at_ms, fee_r, slippage_r}.

    Reject incomplete records. Results are descriptive, not evidence of live alpha.
    """
    groups = defaultdict(list)
    for trade in trades:
        if not isinstance(trade, dict):
            continue
        strategy = trade.get("strategy")
        r = trade.get("realized_r")
        ts = trade.get("closed_at_ms")
        if not isinstance(strategy, str) or not strategy or isinstance(r, bool) or not isinstance(r, (int, float)) or not isinstance(ts, (int, float)) or ts <= 0:
            continue
        fee = trade.get("fee_r", 0)
        slip = trade.get("slippage_r", 0)
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not (-1e8 < v < 1e8) for v in (r, fee, slip)):
            continue
        groups[strategy].append((ts, float(r) - float(fee) - float(slip)))
    results = []
    for strategy, series in groups.items():
        series.sort(key=lambda x: x[0])
        vals = [x[1] for x in series]
        total = sum(vals)
        equity = peak = drawdown = 0.0
        for v in vals:
            equity += v
            peak = max(peak, equity)
            drawdown = max(drawdown, peak - equity)
        wins = sum(v > 0 for v in vals)
        gross_win = sum(v for v in vals if v > 0)
        gross_loss = -sum(v for v in vals if v < 0)
        results.append({"strategy": strategy, "closed": len(vals),
                        "net_r": round(total, 4), "expectancy_r": round(total / len(vals), 4),
                        "win_rate": round(wins / len(vals), 4),
                        "profit_factor": round(gross_win / gross_loss, 4) if gross_loss else None,
                        "max_closed_drawdown_r": round(drawdown, 4),
                        "eligible_for_ranking": len(vals) >= min_closed,
                        "note": "CLOSED_TRADE_DRAWDOWN_NOT_MARK_TO_MARKET"})
    results.sort(key=lambda x: (not x["eligible_for_ranking"],
                                -x["expectancy_r"] if x["eligible_for_ranking"] else 0,
                                -x["closed"], x["strategy"]))
    return {"version": VERSION, "min_closed": min_closed,
            "results": results, "warning": "PAPER_DESCRIPTIVE_ONLY_NOT_OUT_OF_SAMPLE_PROOF"}
