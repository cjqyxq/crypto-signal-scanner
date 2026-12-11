"""Режимы выхода для live/paper-сигналов: plain (исходный TP/SL/время), partial_be (50% на +1R, стоп в БУ), pyramiding (до 2 добавлений).
Симуляция по закрытым свечам журнала paper_journal: порядок внутри бара консервативный — сначала стоп, затем тейк, затем триггеры
(перенос стопа/добавление вступает в силу со СЛЕДУЮЩЕГО бара). Комиссии/проскальзывание те же, что в журнале (FEE, SLIP).
Единица результата — R от начального риска (1R = начальный риск $). Тейк остаётся оригинальным для всех частей."""
from paper_journal import FEE, SLIP, STEPS

PBE = {'fraction': 0.5, 'trigger_r': 1.0}
PYR = {'add_risk_fraction': 0.5, 'max_adds': 2, 'fit_to_cap': True, 'min_add_fraction': 0.05,
       'max_total_risk_pct': {'full': 2.5, 'ramp': 1.25}}


def _out(raw, side):
    return raw * (1 - side * SLIP)


def _net(side, ent, out):
    return side * (out - ent) - FEE * (out + ent)


def be_price(ent, side):
    """Безубыток: вход + комиссии обеих сторон (2 × FEE от цены входа)."""
    return ent * (1 + side * 2 * FEE)


def level(ent, stop, side, r):
    return ent + side * abs(ent - stop) * r


def _bars(bars, entry_ms, exit_ms, step):
    return [b for b in (bars or []) if entry_ms <= b['t'] <= exit_ms - step]


def adds_plan(initial_risk_pct, stage, cfg):
    """Доли начального риска для добавлений с учётом лимита суммарного риска: [f1, f2] (0 = пропуск).
    Инвариант: initial*(1+f1+f2) <= max_total_risk_pct[stage]. fit_to_cap: уменьшать добавление до остатка, иначе пропускать."""
    cfg = dict(PYR, **(cfg or {}))
    cap = float((cfg['max_total_risk_pct'] or {}).get(stage, 2.5))
    allowed = max(cap / float(initial_risk_pct) - 1.0, 0.0) if initial_risk_pct else 0.0
    want = float(cfg['add_risk_fraction'])
    out = []
    for _ in range(int(cfg['max_adds'])):
        f = min(want, allowed) if cfg.get('fit_to_cap', True) else (want if want <= allowed + 1e-12 else 0.0)
        if f < float(cfg['min_add_fraction']):
            f = 0.0
        out.append(int(f * 1e6) / 1e6)
        allowed -= f
    return out


def simulate(t, bars, mode, pbe=None, pyr=None, risk_pct=None, stage='full'):
    """R результата сделки журнала `t` в режиме mode ('plain' | 'partial_be' | 'pyramiding'); None, если данных не хватает."""
    if t.get('status') != 'closed' or not isinstance(t.get('net_r'), (int, float)):
        return None
    if mode == 'plain':
        return float(t['net_r'])
    side = 1 if t['side'] == 'LONG' else -1
    ent, stop0, take = float(t['entry']), float(t['stop']), float(t['take'])
    risk = abs(ent - stop0)
    if risk <= 0:
        return None
    step = STEPS[t['frame']]
    seq = _bars(bars, t['entry_ms'], t['exit_ms'], step)
    if not seq or seq[0]['t'] != t['entry_ms'] or seq[-1]['t'] != t['exit_ms'] - step:
        return None                                                   # свечей нет — оставляем plain
    unit = 1.0 / risk                                                 # qty, при котором стоп = −1R
    pbe = dict(PBE, **(pbe or {}))
    pyr = dict(PYR, **(pyr or {}))
    trig1, trig2 = level(ent, stop0, side, float(pbe['trigger_r'])), level(ent, stop0, side, 2.0)
    stop = stop0
    parts = [(unit, ent)]                                             # (qty, entry) открытые части
    banked = 0.0
    state = 0                                                         # число сработавших триггеров
    f1, f2 = adds_plan(risk_pct, stage, pyr) if (mode == 'pyramiding' and risk_pct) else (0.0, 0.0)
    pending = None                                                    # триггер сработал на этом баре — действует со следующего
    last = len(seq) - 1
    for i, b in enumerate(seq):
        if pending:
            pending()
            pending = None
        hit_stop = b['l'] <= stop if side == 1 else b['h'] >= stop
        hit_take = b['h'] >= take if side == 1 else b['l'] <= take
        if hit_stop or hit_take or i == last:
            if hit_stop:
                raw = min(b['o'], stop) if side == 1 else max(b['o'], stop)
            elif hit_take:
                raw = take
            else:
                raw = b['c']
            out = _out(raw, side)
            if mode == 'partial_be' and state == 0 and hit_take and not hit_stop:
                # тейк достигнут — значит +1R тоже пройден: половина закрывается по триггеру
                f = float(pbe['fraction'])
                banked += f * unit * _net(side, ent, _out(trig1, side))
                parts = [(unit * (1 - f), ent)]
            return round(banked + sum(q * _net(side, e, out) for q, e in parts), 6)
        if mode == 'partial_be' and state == 0:
            if (b['h'] >= trig1) if side == 1 else (b['l'] <= trig1):
                f = float(pbe['fraction'])
                banked += f * unit * _net(side, ent, _out(trig1, side))
                parts = [(unit * (1 - f), ent)]
                state = 1
                be = be_price(ent, side)

                def mv(be=be):
                    nonlocal stop
                    stop = be
                pending = mv
        elif mode == 'pyramiding':
            if state == 0 and ((b['h'] >= trig1) if side == 1 else (b['l'] <= trig1)):
                state = 1
                if f1 > 0:
                    p1 = trig1 * (1 + side * SLIP)
                    be = be_price(ent, side)
                    per = side * (p1 - be) + FEE * (p1 + be)
                    qa = f1 / per if per > 0 else 0.0   # риск добавления f1×(начальный риск $), стоп = БУ
                    parts = parts + [(qa, p1)]

                    def mv1(be=be):
                        nonlocal stop
                        stop = be
                    pending = mv1
                else:
                    be = be_price(ent, side)

                    def mv1b(be=be):
                        nonlocal stop
                        stop = be
                    pending = mv1b
            elif state == 1 and ((side == 1 and take > trig2 and b['h'] >= trig2)
                                 or (side == -1 and take < trig2 and b['l'] <= trig2)):
                state = 2
                if f2 > 0:
                    p2 = trig2 * (1 + side * SLIP)
                    l1 = trig1
                    per = side * (p2 - l1) + FEE * (p2 + l1)
                    qb = f2 / per if per > 0 else 0.0
                    parts = parts + [(qb, p2)]

                    def mv2(l1=l1):
                        nonlocal stop
                        stop = l1
                    pending = mv2
    return None


TRAIL = {'atr_mult': 2.0, 'atr_period': 14, 'max_runner_bars': {'15m': 192, '1h': 96, '4h': 48}, 'keep_take': False}


def atr_series(bars, period=14):
    """ATR по Уайлдеру для каждого бара (None, пока данных меньше period)."""
    out, prev, atr, trs = [], None, None, []
    for b in bars:
        tr = b['h'] - b['l'] if prev is None else max(b['h'] - b['l'], abs(b['h'] - prev), abs(b['l'] - prev))
        prev = b['c']
        if atr is None:
            trs.append(tr)
            if len(trs) >= period:
                atr = sum(trs[-period:]) / period
        else:
            atr = (atr * (period - 1) + tr) / period
        out.append(atr)
    return out


def trail_stop(best, atr, side, mult, floor):
    """Трейлинг-стоп: лучшая цена ∓ mult×ATR, но не хуже floor (БУ/текущего стопа)."""
    lvl = best - side * mult * atr
    return max(lvl, floor) if side == 1 else min(lvl, floor)


def simulate_trail(t, bars, pbe=None, trail=None):
    """Частичная фиксация + трейлинг остатка: (R, done, exit_ms, runner) или None; runner=True, если был +1R.
    До +1R — как журнал (стоп/тейк/выход по времени = результат plain). После частичной фиксации остаток НЕ закрывается
    по времени: стоп в БУ, затем тянется за лучшей ценой на atr_mult×ATR (вступает со следующего бара), тейк — только при
    keep_take. done=False — раннер ещё открыт на последней доступной свече (R посчитан по её закрытию)."""
    if t.get('status') != 'closed' or not isinstance(t.get('net_r'), (int, float)):
        return None
    side = 1 if t['side'] == 'LONG' else -1
    ent, stop0, take = float(t['entry']), float(t['stop']), float(t['take'])
    risk = abs(ent - stop0)
    if risk <= 0:
        return None
    step = STEPS[t['frame']]
    pbe = dict(PBE, **(pbe or {}))
    tr = dict(TRAIL, **(trail or {}))
    allb = sorted((x for x in (bars or [])), key=lambda x: x['t'])
    idx = {x['t']: i for i, x in enumerate(allb)}
    if t['entry_ms'] not in idx or (t['exit_ms'] - step) not in idx:
        return None
    i0, i_end = idx[t['entry_ms']], idx[t['exit_ms'] - step]
    unit = 1.0 / risk
    frac = float(pbe['fraction'])
    trig = level(ent, stop0, side, float(pbe['trigger_r']))
    i_trig = None
    for i in range(i0, i_end + 1):
        b = allb[i]
        if (b['l'] <= stop0) if side == 1 else (b['h'] >= stop0):
            break                                                     # стоп раньше/вместе с триггером — консервативно
        if (b['h'] >= trig) if side == 1 else (b['l'] <= trig):
            i_trig = i
            break
    if i_trig is None:
        return float(t['net_r']), True, int(t['exit_ms']), False      # +1R не было — исход журнала
    banked = frac * unit * _net(side, ent, _out(trig, side))
    q = (1 - frac) * unit
    atrs = atr_series(allb, int(tr['atr_period']))
    mult = float(tr['atr_mult'])
    stop = be_price(ent, side)
    b = allb[i_trig]
    best = b['h'] if side == 1 else b['l']
    if atrs[i_trig]:
        stop = trail_stop(best, atrs[i_trig], side, mult, stop)
    lim = (tr.get('max_runner_bars') or {})
    max_bars = int(lim.get(t['frame'], 96)) if isinstance(lim, dict) else int(lim)
    for i in range(i_trig + 1, len(allb)):
        b = allb[i]
        if (b['l'] <= stop) if side == 1 else (b['h'] >= stop):
            raw = min(b['o'], stop) if side == 1 else max(b['o'], stop)
            return banked + q * _net(side, ent, _out(raw, side)), True, b['t'] + step, True
        if tr.get('keep_take') and ((b['h'] >= take) if side == 1 else (b['l'] <= take)):
            return banked + q * _net(side, ent, _out(take, side)), True, b['t'] + step, True
        if i - i_trig >= max_bars:
            return banked + q * _net(side, ent, _out(b['c'], side)), True, b['t'] + step, True
        best = max(best, b['h']) if side == 1 else min(best, b['l'])
        if atrs[i]:
            stop = trail_stop(best, atrs[i], side, mult, stop)
    last = allb[-1]
    return banked + q * _net(side, ent, _out(last['c'], side)), False, last['t'] + step, True
