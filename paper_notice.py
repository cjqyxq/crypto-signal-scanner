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
    lines=[f"🧪 BingX: {len(setups)} новых PAPER-кандидатов"]
    for z in setups[:max_lines]:
        direction='↑' if z['side']=='LONG' else '↓'
        lines.append(f"• {z['symbol']} {direction} {z['frame']}: {z['strategy']}")
    if len(setups)>max_lines:
        lines.append(f"Ещё {len(setups)-max_lines} в paper_log.json")
    lines.append("Только виртуальные сделки. Вход — на будущей свече после обнаружения.")
    lines.append("НЕ подтверждённая прибыльность. Реальные ордера выключены.")
    return identifier,'\n'.join(lines)
