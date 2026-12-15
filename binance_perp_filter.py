"""Binance USDT-M 永续「可下单」白名单：只扫描在 Binance 也有对应永续合约的币种。

目标：信号来自 BingX 行情，但必须能在 Binance 下单。BingX 上很多小币在
Binance 没有上线（或只有 1000X 变体合约），这类币种不应进入扫描。

设计要点：
* 纯函数解析 Binance /fapi/v1/exchangeInfo（公开 GET，无密钥）；
* 1000X 变体映射：Binance 对小币常用 1000SHIB/1000PEPE 这类合约，BingX 侧
  的 SHIB/PEPE 仍视为可下单；
* GitHub runner 的 IP 可能被 Binance 拒（HTTP 451/403），因此调用方应把
  白名单缓存进 state（见 scanner.py），本模块自身只负责解析与匹配。
"""
from math import isfinite

EXCHANGE_INFO_URL = 'https://fapi.binance.com/fapi/v1/exchangeInfo'
DAY_MS = 86_400_000


def bases(payload):
    """Binance exchangeInfo -> USDT-M 永续的 base 币种集合（如 {'BTC','1000SHIB',...}）。

    字段校验失败时 fail-closed（抛 ValueError），由调用方决定缓存降级。
    """
    syms = payload.get('symbols') if isinstance(payload, dict) else None
    if not isinstance(syms, list):
        raise ValueError('unverified Binance exchangeInfo response')
    out = set()
    for s in syms:
        if not isinstance(s, dict):
            continue
        if s.get('contractType') != 'PERPETUAL':
            continue
        if s.get('quoteAsset') != 'USDT' or s.get('status') != 'TRADING':
            continue
        base = s.get('baseAsset')
        if isinstance(base, str) and base and base.replace('_', '').isalnum():
            out.add(base.upper())
    return out


def listed_on_binance(base, binance_bases):
    """BingX 基础币名 -> Binance 是否有可下单的对应合约（含 1000X 变体）。"""
    if not isinstance(base, str) or not base:
        return False
    b = base.upper()
    return b in binance_bases or ('1000' + b) in binance_bases


def filter_symbols(scan_symbols, binance_bases, pinned=()):
    """交集过滤：保留 Binance 可下单币种；pinned（已有 paper 仓位跟踪）永不过滤。

    返回 (kept, excluded) 两个列表。binance_bases 为空/None 时视为白名单
    不可用，原样返回（fail-open，由调用方记录状态）。
    """
    syms = list(scan_symbols or [])
    pinned_set = set(pinned or ())
    if not binance_bases:
        return syms, []
    kept, excluded = [], []
    for sym in syms:
        if sym in pinned_set or listed_on_binance(sym, binance_bases):
            kept.append(sym)
        else:
            excluded.append(sym)
    return kept, excluded


def cache_whitelist(state, now_ms, fetch, max_age_ms=DAY_MS, force=False):
    """读取/刷新 state['binance_perp'] 白名单缓存（best-effort）。

    - 缓存不超过 max_age_ms 且非强制刷新 -> 直接复用；
    - 否则请求 exchangeInfo，成功后更新缓存；
    - 请求失败 -> 保留旧缓存（如有），errors 记录错误类型。
    返回 (bases_set_or_None, info_dict)。bases 为 None 表示从未成功获取过。
    """
    bp = state.setdefault('binance_perp', {})
    cached = bp.get('bases') if isinstance(bp.get('bases'), list) else None
    fetched_ms = int(bp.get('fetched_ms') or 0)
    fresh = bool(cached) and (now_ms - fetched_ms) < max_age_ms and not force
    info = {'cached': fresh, 'age_hours': round((now_ms - fetched_ms) / 3_600_000, 1) if fetched_ms else None,
            'error': None}
    if not fresh:
        try:
            new_bases = bases(fetch(EXCHANGE_INFO_URL))
            if not new_bases:
                raise ValueError('empty Binance USDT perpetual universe')
            bp['bases'] = sorted(new_bases)
            bp['fetched_ms'] = int(now_ms)
            cached = bp['bases']
            fetched_ms = int(now_ms)
            info.update(cached=False, age_hours=0.0)
        except Exception as exc:  # noqa: BLE001 — best-effort：失败沿用缓存
            info['error'] = f'{type(exc).__name__}'
    info['count'] = len(cached) if cached else 0
    return (set(cached) if cached else None), info
