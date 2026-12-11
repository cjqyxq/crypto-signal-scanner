import json
import re
import urllib.parse
import urllib.request

def to_zh(text: str) -> str:
    # 如果不包含俄文西里尔字母，直接原样返回
    if not text or not re.search(r"[\u0400-\u04FF]", text):
        return text
    try:
        url = (
            "https://translate.googleapis.com/translate_a/single"
            "?client=gtx&sl=ru&tl=zh-CN&dt=t&q="
            + urllib.parse.quote(text)
        )
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        translated = "".join(part[0] for part in data[0] if part and part[0])
        return translated if translated.strip() else text
    except Exception:
        # 网络超时或接口波动时自动退回俄文原文，保证信号不丢失
        return text
