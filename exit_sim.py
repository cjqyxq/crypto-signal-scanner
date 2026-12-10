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
