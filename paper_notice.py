"""One readable Telegram research notification for newly REGISTERED PAPER probes.

This is not a LIVE signal. Do not notify candidates that failed journal
validation or reuse the previous literal-backslash-n formatting bug.
"""
import hashlib

def prepare(setups,max_lines=8):
    if not setups:return None
    keys=sorted(f"{z['symbol']}:{z['frame']}:{z['strategy']}:{z['signal_open_ms']}"
                for z in setups)
    identifier='PAPER_BATCH:'+hashlib.sha256('|'.join(keys).encode()).hexdigest()[:20]
    lines=[f"🧪 BingX：{len(setups)} 个新的模拟盘候选"]
    for z in setups[:max_lines]:
        direction='↑' if z['side']=='LONG' else '↓'
        lines.append(f"• {z['symbol']} {direction} {z['frame']}: {z['strategy']}")
    if len(setups)>max_lines:
        lines.append(f"另有 {len(setups)-max_lines} 个见 paper_log.json")
    lines.append("仅为虚拟模拟交易。入场基于发现信号后的下一根K线。")
    lines.append("盈利能力尚未验证。真实下单功能已禁用。")
    return identifier,'\n'.join(lines)
