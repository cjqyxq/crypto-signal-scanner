"""Ликвидации: Telegram-алерты (информирование) + события для двух paper-моделей LIQ_CONTINUATION_15M / LIQ_REVERSAL_15M.
Источник 1: публичный OKX /api/v5/public/liquidation-orders (по uly, state=filled; USD = sz × ctVal × bkPx; последние ≤100 событий на монету).
Источник 2 (резерв, если OKX недоступен с IP раннера): падение Open Interest BingX за час + ценовой ход (косвенно; только алерт, без моделей).
Семантика направления: ликвидации ЛОНГОВ (принудительная продажа) → «возможное продолжение вниз → смотреть шорт»;
ликвидации ШОРТОВ → «возможное продолжение вверх → смотреть лонг». Это информация, не торговый приказ.
Окно алерта — 15 минут; не более max_per_day алертов за сутки UTC, дедуп по (сутки, четверть часа), общий кулдаун.
События по 15m-барам копятся в state['liq']['bars'] (только рыночные объёмы), по ним строятся paper-кандидаты."""
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

OKX = 'https://www.okx.com/api/v5/public/'
HOUR = 3_600_000
STEP = 900_000
CONT = 'LIQ_CONTINUATION_15M'
REV = 'LIQ_REVERSAL_15M'
NAMES = (CONT, REV)


def http_json(url, params, timeout=8):
    req = urllib.request.Request(url + '?' + urllib.parse.urlencode(params), headers={'User-Agent': 'WealthScanner/0.1'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def okx_events(fetch, sym, ctval_cache):
    """-> [(ts_ms, 'long'|'short', usd)] — ликвидированная сторона позиции. Бросает исключение при ошибке OKX."""
    uly = sym + '-USDT'
    if sym not in ctval_cache:
        d = fetch(OKX + 'instruments', {'instType': 'SWAP', 'uly': uly})
        if str(d.get('code')) != '0' or not d.get('data'):
            raise ValueError('okx instruments ' + str(d.get('code')))
        ctval_cache[sym] = float(d['data'][0]['ctVal'])
    ct = ctval_cache[sym]
    d = fetch(OKX + 'liquidation-orders', {'instType': 'SWAP', 'uly': uly, 'state': 'filled', 'limit': 100})
    if str(d.get('code')) != '0':
        raise ValueError('okx liquidation ' + str(d.get('code')))
    out = []
    for blk in d.get('data') or []:
        for x in blk.get('details') or []:
            side = x.get('posSide')
            if side not in ('long', 'short'):
                side = 'long' if x.get('side') == 'sell' else 'short'
            out.append((int(x['ts']), side, float(x['sz']) * ct * float(x['bkPx'])))
    return out


def bucket(events):
    """{bar_t: {'long': usd, 'short': usd}} по 15m-барам."""
    out = {}
    for ts, side, usd in events:
        b = out.setdefault(ts // STEP * STEP, {'long': 0.0, 'short': 0.0})
        b[side] += usd
    return out


def window_sum(events, now_ms, minutes):
    since = now_ms - minutes * 60_000
    s = {'long': 0.0, 'short': 0.0}
    for ts, side, usd in events:
        if ts >= since:
            s[side] += usd
    return s


def oi_proxy(state, market, sym, now_ms):
    """(oi_drop_pct, price_chg_pct) за ~60 мин по сохранённому ряду OI и 15m/1h-свечам; None, если данных нет."""
    rows = (state.get('oi_series') or {}).get(sym) or []
    if len(rows) < 2:
        return None
    last = rows[-1]
    base = min(rows, key=lambda r: abs(r[0] - (last[0] - HOUR)))
    if abs(base[0] - (last[0] - HOUR)) > 20 * 60_000 or base[0] >= last[0] or base[1] <= 0:
        return None
    drop = (last[1] / base[1] - 1) * 100
    bars = sorted(market.get((sym, '15m')) or [], key=lambda b: b['t'])
    if len(bars) >= 6:
        ch = (bars[-1]['c'] / bars[-5]['c'] - 1) * 100
    else:
        bars = sorted(market.get((sym, '1h')) or [], key=lambda b: b['t'])
        if len(bars) < 3:
            return None
        ch = (bars[-1]['c'] / bars[-2]['c'] - 1) * 100
    return round(drop, 2), round(ch, 2)


def fmt_usd(v):
    return f'${v / 1e6:.1f}M' if v >= 1e6 else f'${v / 1e3:.0f}K'


def semantics(long_usd, short_usd, dominance=0.6):
    """(текст направления, доминирующая сторона 'long'|'short'|None)."""
    tot = long_usd + short_usd
    if tot <= 0:
        return '', None
    if long_usd / tot >= dominance:
        return 'ликвидации лонгов → возможное продолжение вниз → смотреть шорт', 'long'
    if short_usd / tot >= dominance:
        return 'ликвидации шортов → возможное продолжение вверх → смотреть лонг', 'short'
    return 'ликвидации смешанные — явного перекоса нет', None


def alert_text(window, per_coin, long_usd, short_usd, dominance):
    tot = long_usd + short_usd
    sem, _ = semantics(long_usd, short_usd, dominance)
    top = sorted(per_coin.items(), key=lambda kv: -kv[1])[:4]
    coins = ', '.join(f'{s} {fmt_usd(v)}' for s, v in top if v > 0)
    return (f"💥 Ликвидации за {window} мин (OKX): ≈{fmt_usd(tot)} всего — лонги {fmt_usd(long_usd)} / шорты {fmt_usd(short_usd)}. "
            f"По монетам: {coins}. {sem[:1].upper() + sem[1:]}. Только OKX — реальный рынок больше. Это информация, не сигнал.")


def run(state, market, now_ms, cfg, fetch=None, sleep=time.sleep):
    """-> (notifications [(key, text)], info). Никогда не бросает исключений. Заполняет state['liq']['bars'] для моделей."""
    info = {'source': None, 'errors': [], 'checked': 0, 'coins_ok': 0}
    if not (cfg or {}).get('enabled', True):
        info['source'] = 'disabled'
        return [], info
    fetch = fetch or http_json
    day = datetime.fromtimestamp(now_ms / 1000, timezone.utc).strftime('%Y-%m-%d')
    st = state.setdefault('liq', {})
    st.setdefault('ctval', {}); st.setdefault('last_alert', 0); st.setdefault('bars', {})
    quarter = datetime.fromtimestamp(now_ms / 1000, timezone.utc).strftime('%H') + str(
        datetime.fromtimestamp(now_ms / 1000, timezone.utc).minute // 15)
    already = sum(1 for k in (state.get('notified') or {}) if k.startswith(f'LIQ:{day}:'))
    window = int(cfg.get('window_min', 15))
    thr = cfg.get('thresholds_usd') or {}
    dom = float(cfg.get('dominance', 0.6))
    per_coin, tot_long, tot_short, hits = {}, 0.0, 0.0, []
    okx_dead = False
    net_fail = 0
    fallback = []
    for i, sym in enumerate(cfg.get('symbols') or ['BTC', 'ETH', 'SOL']):
        info['checked'] += 1
        ev = None
        if not okx_dead:
            try:
                ev = okx_events(fetch, sym, st['ctval'])
                info['source'] = 'okx'
                info['coins_ok'] += 1
                net_fail = 0
            except Exception as e:
                code = getattr(e, 'code', None) or type(e).__name__
                if len(info['errors']) < 4:
                    info['errors'].append(f'okx:{code}')
                if not isinstance(e, ValueError):
                    net_fail += 1
                    if getattr(e, 'code', None) in (451, 403, 418, 429) or net_fail >= 2:
                        okx_dead = True                # закрыт по IP / два сетевых отказа подряд — остальные монеты не пробуем
        if ev is not None:
            bk = st['bars'].setdefault(sym, {})
            for t, v in bucket(ev).items():
                old = bk.get(str(t), {'long': 0.0, 'short': 0.0})
                bk[str(t)] = {'long': round(max(old['long'], v['long']), 0), 'short': round(max(old['short'], v['short']), 0)}
            for t in sorted(bk, key=int)[:-12]:
                del bk[t]
            w = window_sum(ev, now_ms, window)
            tot = w['long'] + w['short']
            per_coin[sym] = tot
            tot_long += w['long']; tot_short += w['short']
            if tot >= float(thr.get(sym, cfg.get('default_threshold_usd', 400_000))):
                hits.append(sym)
        else:
            fallback.append(sym)
        if i:
            sleep(0.15)
    out = []
    left = int(cfg.get('max_per_day', 2)) - already
    cooldown_ok = now_ms - st['last_alert'] >= float(cfg.get('cooldown_hours', 1)) * HOUR
    key = f'LIQ:{day}:{quarter}'
    total_hit = tot_long + tot_short >= float(cfg.get('total_threshold_usd', 4_000_000))
    if left > 0 and cooldown_ok and key not in (state.get('notified') or {}) and (hits or total_hit) and per_coin:
        out.append((key, alert_text(window, per_coin, tot_long, tot_short, dom)))
        st['last_alert'] = now_ms
        left -= 1
    # резерв по OI только если OKX недоступен совсем
    if fallback and not per_coin and left > 0 and cooldown_ok and not out:
        for sym in fallback:
            px = oi_proxy(state, market, sym, now_ms)
            if px:
                info['source'] = info['source'] or 'oi_fallback'
                drop, ch = px
                if drop <= -float(cfg.get('oi_drop_pct', 1.5)) and abs(ch) >= float(cfg.get('oi_price_pct', 1.0)):
                    who = 'лонгов → возможное продолжение вниз → смотреть шорт' if ch < 0 else 'шортов → возможное продолжение вверх → смотреть лонг'
                    out.append((f'LIQ:{day}:{sym}:{quarter}',
                                f"💥 Вероятные ликвидации {sym} (по OI BingX): OI {drop:+.1f}% за час, цена {ch:+.1f}% — "
                                f"похоже на ликвидации {who}. Косвенная оценка (OKX недоступен). Это информация, не сигнал."))
                    st['last_alert'] = now_ms
                    break
    return out, info


def _atr(bars, n=14):
    val = None
    for i, b in enumerate(bars):
        p = bars[i - 1]['c'] if i else b['c']
        tr = max(b['h'] - b['l'], abs(b['h'] - p), abs(b['l'] - p))
        val = tr if val is None else (val * (n - 1) + tr) / n
    return val


def candidates(state, market, cfg):
    """Paper-кандидаты по накопленным 15m-событиям.
    LIQ_CONTINUATION_15M: последний закрытый 15m-бар с каскадом (>= порога, перекос >= model_dominance) → сделка В СТОРОНУ каскада
      (ликвидации лонгов → SHORT, шортов → LONG); стоп 1.5×ATR14, RR 2, 8 баров.
    LIQ_REVERSAL_15M: каскад был на предпоследнем баре, а последний бар «закрылся обратно» (против каскада: зелёный и close выше close каскадного бара
      после ликвидаций лонгов / красный и ниже после шортов) → фейд; стоп за экстремумом каскадного бара (мин. 0.2%), RR 2, 8 баров.
    -> (список кандидатов, {имя: статус})."""
    status = {CONT: 'NO_EVENTS', REV: 'NO_EVENTS'}
    out = []
    if not (cfg or {}).get('models', True):
        return out, {CONT: 'DISABLED', REV: 'DISABLED'}
    thr = cfg.get('thresholds_usd') or {}
    dom = float(cfg.get('model_dominance', 0.65))
    bars_state = (state.get('liq') or {}).get('bars') or {}
    for sym, bk in bars_state.items():
        bars = market.get((sym, '15m'))
        if not bars or len(bars) < 20 or not bk:
            continue
        limit = float(thr.get(sym, cfg.get('default_threshold_usd', 400_000)))
        last, prev = bars[-1], bars[-2]
        atr = _atr(bars[-60:])
        for casc, kind in ((last, 'cont'), (prev, 'rev')):
            ev = bk.get(str(casc['t']))
            if not ev:
                continue
            tot = ev['long'] + ev['short']
            if tot < limit or max(ev['long'], ev['short']) / tot < dom:
                continue
            dom_side = 'long' if ev['long'] >= ev['short'] else 'short'
            px = last['c']
            if kind == 'cont':
                side = 'SHORT' if dom_side == 'long' else 'LONG'
                dist = 1.5 * atr if atr else None
                name = CONT
            else:
                if dom_side == 'long':
                    ok = last['c'] > last['o'] and last['c'] > casc['c']
                    side, name = 'LONG', REV
                    stop = casc['l']
                else:
                    ok = last['c'] < last['o'] and last['c'] < casc['c']
                    side, name = 'SHORT', REV
                    stop = casc['h']
                if not ok:
                    status[REV] = 'NO_REVERSAL_CONFIRMATION'
                    continue
                dist = abs(px - stop)
            if not dist or dist / px < 0.002 or dist / px > 0.20:
                status[name] = 'STOP_OUT_OF_RANGE'
                continue
            stop_p = px - dist if side == 'LONG' else px + dist
            take = px + 2 * dist if side == 'LONG' else px - 2 * dist
            if min(stop_p, take) <= 0:
                continue
            status[name] = 'CANDIDATE'
            out.append(dict(strategy=name, symbol=sym, source='BingX', frame='15m', side=side, signal_open_ms=last['t'],
                            reference_close=px, stop=stop_p, take=take, stop_pct_actual=round(dist / px * 100, 3),
                            liq_long_usd=round(ev['long']), liq_short_usd=round(ev['short']), liq_bar_ms=casc['t']))
    return out, status
