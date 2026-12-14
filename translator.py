import json
import re
import urllib.parse
import urllib.request

# 高频交易字段本地兜底词典（即使外网接口限流也能看懂核心信息）
FALLBACK_DICT = {
    "Торговля разрешена": "允许交易",
    "Только A: выкл": "仅推送A级: 关闭",
    "Только A: вкл": "仅推送A级: 开启",
    "Этап: разгон": "阶段: 起步期",
    "Этап риска": "风险阶段",
    "Макс. риск": "最大风险",
    "Сигналов вчера": "昨日信号数",
    "ещё открыто": "仍在持仓",
    "по времени": "超时平仓",
    "Защита: не срабатывала": "风控保护: 未触发",
    "данных мало": "样本不足",
    "нет закрытых сделок": "暂无已平仓交易",
    "активна": "运行中",
    "низкий приоритет": "低优先级",
    "кандидат на повышение до live": "候选晋升至实盘",
    "отключить paper-учёт": "建议关闭模拟盘统计",
    "ЛОНГ": "LONG(做多)",
    "ШОРТ": "SHORT(做空)",
    "Вход": "入场价",
    "Стоп": "止损价",
    "Тейк": "止盈价",
    "Плечо": "杠杆",
    "Риск": "风险",
    "Маржа": "保证金",
}

def _fallback_replace(text: str) -> str:
    for ru, zh in FALLBACK_DICT.items():
        text = text.replace(ru, zh)
    return text

def _translate_chunk(chunk: str) -> str:
    url = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=ru&tl=zh-CN&dt=t"
    data = urllib.parse.urlencode({"q": chunk}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Content-Type": "application/x-www-form-urlencoded;charset=utf-8",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        res = json.loads(resp.read().decode("utf-8"))
    return "".join(part[0] for part in res[0] if part and part[0])

def to_zh(text: str) -> str:
    if not text or not re.search(r"[\u0400-\u04FF]", text):
        return text
    try:
        # 按行切分为每段不超过 800 字符，避免长周报触发接口限制
        lines = text.splitlines(keepends=True)
        chunks, buf = [], ""
        for line in lines:
            if len(buf) + len(line) > 800 and buf:
                chunks.append(buf)
                buf = line
            else:
                buf += line
        if buf:
            chunks.append(buf)

        out = "".join(_translate_chunk(c) for c in chunks)
        return out if out.strip() else _fallback_replace(text)
    except Exception as e:
        print(f"[translator warning] {e}")
        return _fallback_replace(text)
