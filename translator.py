import json
import re
import time
import urllib.parse
import urllib.request

# 1. 高频交易字段与固定句式映射（先做本地替换，减少机器翻译漏翻/生硬直译）
PHRASE_MAP = {
    "ТОРГОВЫЙ СИГНАЛ": "交易信号",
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
    "лимит post-only": "限价单(Post-Only)",
    "По рынку": "市价单",
    "Депозит (настройка)": "本金(设置)",
    "Модель": "模型",
    "Грейд": "评级",
    "оценка": "评分",
    "потолок": "上限",
    "закрыть": "平仓",
    "стоп в БУ": "止损移至保本(BE)",
    "в БУ": "至保本(BE)",
    "Мин. ордер": "最小下单",
    "Бот ордера не ставит: решение и исполнение — за тобой.": "机器人不会自动下单：决策与执行由你决定。",
    "ставь сразу.": "请立即挂好。",
    "ЛОНГ": "LONG(做多)",
    "ШОРТ": "SHORT(做空)",
    "Вход": "入场价",
    "Стоп": "止损价",
    "Тейк": "止盈价",
    "Плечо": "杠杆",
    "Риск": "风险",
    "Маржа": "保证金",
}

# 2. 常见缩写正则替换（如 "2 св. 15m" -> "2 根 15m K线"）
REGEX_MAP = [
    (re.compile(r"\bБУ\b"), "保本(BE)"),
    (re.compile(r"(\d+)\s*св\."), r"\1 根K线"),
    (re.compile(r"\bсв\."), "K线"),
]


def _local_replace(text: str) -> str:
    for ru, zh in PHRASE_MAP.items():
        if ru in text:
            text = text.replace(ru, zh)
    for pattern, repl in REGEX_MAP:
        text = pattern.sub(repl, text)
    return text


def _request_google_translate(chunk: str, retries: int = 1) -> str:
    url = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=ru&tl=zh-CN&dt=t"
    payload = urllib.parse.urlencode({"q": chunk}).encode("utf-8")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Content-Type": "application/x-www-form-urlencoded;charset=utf-8",
    }

    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            translated = "".join(part[0] for part in (data[0] or []) if part and part[0])
            if translated.strip():
                return translated
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.8)

    if last_err:
        raise last_err
    raise RuntimeError("Empty translation result")


def _translate_chunk_safe(chunk: str) -> str:
    prepared = _local_replace(chunk)
    if not re.search(r"[\u0400-\u04FF]", prepared):
        return prepared
    try:
        translated = _request_google_translate(prepared, retries=1)
        # 翻译后再跑一次本地词典，修正机器翻译把术语翻偏的地方
        return _local_replace(translated)
    except Exception as e:
        print(f"[translator warning] chunk fallback: {e}")
        return prepared


def to_zh(text: str) -> str:
    if not text or not re.search(r"[\u0400-\u04FF]", text):
        return _local_replace(text) if text else text

    lines = text.splitlines(keepends=True)
    chunks, buf = [], ""
    for line in lines:
        if len(buf) + len(line) > 750 and buf:
            chunks.append(buf)
            buf = line
        else:
            buf += line
    if buf:
        chunks.append(buf)

    result_parts = [_translate_chunk_safe(c) for c in chunks]
    merged = "".join(result_parts)
    # 若某些段落拼接时缺少换行，补齐换行避免粘连
    merged = re.sub(r"([^\n])((?:入场价|止损价|止盈价|杠杆|风险|保证金|模型|评级)[:：])", r"\1\n\2", merged)
    return merged
