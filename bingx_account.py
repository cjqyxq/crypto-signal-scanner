"""BingX 只读账户访问权限（USDT-M 永续合约）。仅签名 GET 和硬白名单路径。

安全规则（公共存储库、公共日志）：
* 客户端实际上无法将除 GET 之外的任何内容发送到允许的路径（发送前检查）；
* 密钥、签名、余额、仓位、损益不会打印或写入任何文件 - 仅写入内存；
* 输出 出场 仅通用状态：“正常”/错误代码。
"""
import hashlib
import hmac
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import portfolio

BASE = 'https://open-api.bingx.com'
ALLOWED_PATHS = frozenset({
    '/openApi/swap/v2/user/balance',            # 余额/权益 USDT-M
    '/openApi/swap/v2/user/positions',          # 未平仓头寸
    '/openApi/swap/v2/user/income',             # 盈亏历史/佣金/资金
    '/openApi/swap/v2/trade/allFillOrders',     # execution history (closed transactions)
    '/openApi/swap/v2/trade/openOrders',        # 开放/有条件订单（只读：是否有 止损 在位置）
})
# 明确禁止（纵深防御）：即使允许名单被错误地扩大
DENY_RE = re.compile(r'(?i)(trade/order|placeorder|cancel|close|leverage|margin|transfer|withdraw|'
                     r'positionside|listenkey|batch|replace|test|oco|twap|trigger|copytrading|subaccount|apikey)')
DAY_MS = 86_400_000


class GuardError(Exception):
    """该请求未通过白名单 - 它未到达网络。"""


class AccountError(Exception):
    """没有秘密的广义错误：.code 是一个简短、安全的代码。"""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def check_request(method, path, body=None, host=BASE):
    if str(method).upper() != 'GET':
        raise GuardError('only GET allowed')
    if body:
        raise GuardError('body not allowed')
    if not isinstance(path, str) or not path.startswith('/') or '?' in path or '#' in path or '..' in path or '//' in path:
        raise GuardError('bad path')
    if host != BASE:
        raise GuardError('host not allowed')
    if DENY_RE.search(path.replace('allFillOrders', 'allFills')):
        raise GuardError('denied path')
    if path not in ALLOWED_PATHS:
        raise GuardError('path not in allowlist')
    return True


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def sign(secret, query):
    return hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()


class Client:
    """签署 GET 客户端。 The keys are only in memory;他们不属于例外或代表。"""

    def __init__(self, api_key, secret, timeout=10, opener=None, clock=time.time, max_calls=16):
        self._key, self._secret = api_key, secret
        self.timeout, self.clock, self.max_calls, self.calls = timeout, clock, max_calls, 0
        self._opener = opener or urllib.request.build_opener(_NoRedirect)

    def __repr__(self):
        return '<BingXReadOnlyClient>'

    def get(self, path, params=None):
        check_request('GET', path)                       # 在执行任何操作之前将其列入白名单
        if self.calls >= self.max_calls:
            raise AccountError('call_budget')
        self.calls += 1
        q = dict(params or {})
        q['timestamp'] = int(self.clock() * 1000)
        q['recvWindow'] = 5000
        qs = urllib.parse.urlencode(q)
        url = f'{BASE}{path}?{qs}&signature={sign(self._secret, qs)}'
        req = urllib.request.Request(url, method='GET', headers={'X-BX-APIKEY': self._key,
                                                                'User-Agent': 'WealthScanner/0.1'})
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                doc = json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            try:
                doc = json.loads(e.read().decode())
            except Exception:
                raise AccountError(f'http_{e.code}') from None
        except Exception as e:
            raise AccountError('network_' + type(e).__name__) from None
        code = str(doc.get('code', 0)) if isinstance(doc, dict) else 'bad_payload'
        if code != '0':
            raise AccountError(f'api_{code}')
        return doc.get('data')


# ---------- analysis of answers ----------

def _f(x, default=0.0):
    try:
        v = float(x)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def parse_equity(data):
    d = data.get('balance') if isinstance(data, dict) and 'balance' in data else data
    if isinstance(d, list):
        d = next((x for x in d if str(x.get('asset', 'USDT')).upper() == 'USDT'), d[0] if d else None)
    if not isinstance(d, dict):
        return None
    eq = _f(d.get('equity'), None) if d.get('equity') is not None else None
    if eq is None:
        eq = _f(d.get('balance'), 0.0) + _f(d.get('unrealizedProfit'), 0.0)
    return eq if eq > 0 else None


def parse_positions(data):
    """->（具有未平仓头寸的基本代码集，未实现盈亏总额）。"""
    rows = data if isinstance(data, list) else (data or {}).get('positions', []) if isinstance(data, dict) else []
    syms, unreal = set(), 0.0
    for p in rows:
        if abs(_f(p.get('positionAmt'))) > 0:
            syms.add(str(p.get('symbol', '')).upper().replace('-USDT', '').replace('USDT', ''))
            unreal += _f(p.get('unrealizedProfit'))
    return syms, unreal


def parse_positions_detail(data):
    """“投资组合”部分的未平仓头寸（仅限内存）：[{'sym','side','entry','qty','notional','upnl'}]."""
    rows = data if isinstance(data, list) else (data or {}).get('positions', []) if isinstance(data, dict) else []
    out = []
    for p in rows:
        amt = _f(p.get('positionAmt'))
        if abs(amt) <= 0:
            continue
        ps = str(p.get('positionSide') or '').upper()
        side = ps if ps in ('LONG', 'SHORT') else ('LONG' if amt > 0 else 'SHORT')
        entry = _f(p.get('avgPrice') if p.get('avgPrice') is not None else p.get('entryPrice'))
        notional = abs(_f(p.get('positionValue'))) or abs(amt) * (entry or _f(p.get('markPrice')))
        lev = _f(p.get('leverage'), 0.0)
        liq = _f(p.get('liquidationPrice'), 0.0)
        mark = _f(p.get('markPrice'), 0.0)
        out.append({'sym': portfolio.base_symbol(p.get('symbol')), 'side': side, 'entry': entry, 'qty': abs(amt),
                    'notional': notional, 'upnl': _f(p.get('unrealizedProfit')),
                    'lev': lev or None, 'liq': liq if liq > 0 else None, 'mark': mark if mark > 0 else None,
                    'pid': str(p.get('positionId') or ''), 'opened': int(_f(p.get('createTime'), 0)) or None,
                    'raw_symbol': str(p.get('symbol') or '')})
    return out


STOP_TYPES = frozenset({'STOP_MARKET', 'STOP', 'TRAILING_STOP_MARKET', 'TRAILING_TP_SL', 'TRIGGER_MARKET', 'TRIGGER_LIMIT'})


def parse_open_orders(data):
    """未结订单 -> [{'sym','side','pos_side','type','stop'}]（仅在内存中）。 止损 = STOP* 类型的条件指令。"""
    rows = data if isinstance(data, list) else (data or {}).get('orders', []) if isinstance(data, dict) else []
    out = []
    for o in rows:
        if not isinstance(o, dict):
            continue
        ps = str(o.get('positionSide') or '').upper()
        out.append({'sym': portfolio.base_symbol(o.get('symbol')), 'side': str(o.get('side') or '').upper(),
                    'pos_side': ps if ps in ('LONG', 'SHORT') else None,
                    'type': str(o.get('type') or o.get('origType') or '').upper(),
                    'stop': _f(o.get('stopPrice'), 0.0) or None})
    return out


def parse_fills(data):
    rows = data.get('fill_orders') or data.get('fills') or [] if isinstance(data, dict) else (data or [])
    return rows if isinstance(rows, list) else []


def closing_orders(fills, since_ms=0):
    """平仓订单 = 执行已实现的订单Pnl != 0。"""
    ids = set()
    for x in fills:
        if _f(x.get('realizedPnl')) != 0 and int(_f(x.get('time'), 0)) >= since_ms:
            ids.add(str(x.get('orderId') or x.get('tradeId')))
    return len(ids)


def parse_date_ms(text):
    try:
        return int(datetime.strptime(str(text), '%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp() * 1000)
    except ValueError:
        return 0


def peak_from_income(equity, unrealized, rows):
    """巅峰 权益 每个盈利历史窗口（仅限内存）：曲线 = 累计 REALIZED_PNL+TRADING_FEE+FUNDING_FEE
    （翻译/本金 不考虑），当前点 = 金额 + 未实现盈亏。 peak = equity + (max − current)."""
    trade = sorted(((int(_f(r.get('time'), 0)), _f(r.get('income'))) for r in rows
                    if r.get('incomeType') in ('REALIZED_PNL', 'TRADING_FEE', 'FUNDING_FEE')), key=lambda x: x[0])
    cum, top = 0.0, 0.0
    for _, v in trade:
        cum += v
        top = max(top, cum)
    now = cum + float(unrealized or 0.0)
    return float(equity) + max(top, now) - now


def snapshot(cfg, env, now_ms, client=None, sleep=time.sleep, report_days=0):
    """Account snapshot (in memory only). Each part is independent and may not work.

    {'ok': bool, 'reason': str|None, 'parts': {'balance','positions','pnl','history'} ->“好的”|代码，
     'equity','open_symbols','pnl_today','closed_trades'}"""
    out = {'ok': False, 'reason': None, 'parts': {}, 'equity': None, 'open_symbols': None, 'pnl_today': None, 'open_orders': None,
           'unrealized': None, 'closed_trades': None, 'pnl_prev': None, 'pnl_since': None,
           'positions': None, 'trades': None, 'balance_raw': None, 'positions_raw': None, 'peak_equity': None, 'net_pnl_since': None}
    if not cfg.get('enabled', True):
        out['reason'] = 'disabled'
        return out
    key, secret = (env.get('BINGX_API_KEY') or '').strip(), (env.get('BINGX_SECRET_KEY') or '').strip()
    if client is None:
        if not key or not secret:
            out['reason'] = 'no BINGX_API_KEY/BINGX_SECRET_KEY keys'
            return out
        client = Client(key, secret, timeout=float(cfg.get('timeout_s', 10)), max_calls=int(cfg.get('max_calls', 16)))
    day0 = now_ms // DAY_MS * DAY_MS

    def part(name, fn):
        try:
            out['parts'][name] = 'ok'
            return fn()
        except AccountError as e:
            out['parts'][name] = e.code
        except GuardError:
            out['parts'][name] = 'guard'
        except Exception:
            out['parts'][name] = 'error'
        return None

    if cfg.get('use_equity', True) or cfg.get('need_balance_parts'):
        raw_bal = part('balance', lambda: client.get('/openApi/swap/v2/user/balance'))
        out['equity'] = parse_equity(raw_bal) if raw_bal is not None else None
        out['balance_raw'] = raw_bal                              # only in memory (account summary)
        if out['parts'].get('balance') == 'ok' and out['equity'] is None:
            out['parts']['balance'] = 'no_equity'
    if cfg.get('use_positions_filter', True) or cfg.get('use_daily_pnl', True):
        raw_pos = part('positions', lambda: client.get('/openApi/swap/v2/user/positions'))
        if raw_pos is not None:
            out['open_symbols'], out['unrealized'] = parse_positions(raw_pos)
            out['positions'] = parse_positions_detail(raw_pos)
            out['positions_raw'] = raw_pos                        # only in memory (account summary)

    if cfg.get('watch_orders') and out['positions']:             # 止损 仅在未结订单中可见（GET，仅在内存中）
        raw_ord = part('orders', lambda: client.get('/openApi/swap/v2/trade/openOrders'))
        if raw_ord is not None:
            out['open_orders'] = parse_open_orders(raw_ord)

    def today_pnl():
        rows = client.get('/openApi/swap/v2/user/income', {'startTime': day0, 'endTime': now_ms, 'limit': 1000})
        return sum(_f(r.get('income')) for r in (rows or [])
                   if r.get('incomeType') in ('REALIZED_PNL', 'TRADING_FEE', 'FUNDING_FEE'))
    if cfg.get('use_daily_pnl', True):
        realized = part('pnl', today_pnl)
        if realized is not None and out['unrealized'] is not None:
            out['pnl_today'] = realized + out['unrealized']

    all_fills = []

    def history():
        since = max(parse_date_ms(cfg.get('count_trades_since', '')), now_ms - 85 * DAY_MS)
        # 投资组合窗口“从开始日期”更宽：最小投资组合回顾天数（以查看 入场 空缺职位）
        start = max(now_ms - 85 * DAY_MS, min(since, now_ms - int(cfg.get('portfolio_lookback_days', 7)) * DAY_MS))
        total, t, seen_ids = set(), start, set()
        while t < now_ms:
            end = min(t + 7 * DAY_MS - 1, now_ms)
            fills = parse_fills(client.get('/openApi/swap/v2/trade/allFillOrders',
                                           {'tradingUnit': 'COIN', 'startTs': t, 'endTs': end}))
            for x in fills:
                fid = str(x.get('tradeId') or '') + '/' + str(x.get('orderId') or '') + '/' + str(x.get('time'))
                if fid in seen_ids:
                    continue
                seen_ids.add(fid)
                all_fills.append(x)
                if _f(x.get('realizedPnl')) != 0 and int(_f(x.get('time'), 0)) >= since:
                    total.add(str(x.get('orderId') or x.get('tradeId')))
            t = end + 1
            if t < now_ms:
                sleep(0.25)
        return len(total)
    out['closed_trades'] = part('history', history)
    if out['parts'].get('history') == 'ok':
        try:
            trs = portfolio.build_trades(all_fills)
            secret = (env.get('BINGX_SECRET_KEY') or '').strip() or 'no-secret'
            for tr in trs:
                if tr['closed']:
                    tr['hid'] = portfolio.trade_hid(secret, tr)
            out['trades'] = trs
            since_ms = parse_date_ms(cfg.get('count_trades_since', ''))
            n_closed = sum(1 for tr in trs if tr['closed'] and (tr['exit_t'] or 0) >= since_ms)
            if n_closed or not out['closed_trades']:
                out['closed_trades'] = n_closed          # number of real closed trades (not orders) for 起步期 风险
        except Exception:
            out['trades'] = None

    def income_sum(lo, hi):
        total, t = 0.0, lo
        while t < hi:
            end = min(t + 3 * DAY_MS - 1, hi)
            rows = client.get('/openApi/swap/v2/user/income', {'startTime': t, 'endTime': end, 'limit': 1000})
            total += sum(_f(r.get('income')) for r in (rows or [])
                         if r.get('incomeType') in ('REALIZED_PNL', 'TRADING_FEE', 'FUNDING_FEE'))
            t = end + 1
            if t < hi:
                sleep(0.25)
        return total
    if report_days and cfg.get('use_daily_pnl', True):          # only when the daily report goes off in this run
        out['pnl_prev'] = part('report_pnl', lambda: income_sum(day0 - int(report_days) * DAY_MS, day0 - 1))
        since = parse_date_ms(cfg.get('count_trades_since', ''))
        if since and out['pnl_prev'] is not None:
            out['pnl_since'] = part('report_total', lambda: income_sum(since, day0 - 1))
    if cfg.get('peak_lookback_days') and out['equity'] is not None:
        # 交易曲线的峰值 - 仅在内存中（未写入任何地方）：来自 REALIZED_PNL+佣金+资金，无需转账
        lo = max(parse_date_ms(cfg.get('count_trades_since', '')), now_ms - int(cfg['peak_lookback_days']) * DAY_MS)

        def income_rows():
            rows_all, t = [], lo
            while t < now_ms:
                end = min(t + 7 * DAY_MS - 1, now_ms)
                rows = client.get('/openApi/swap/v2/user/income', {'startTime': t, 'endTime': end, 'limit': 1000})
                rows_all.extend(r for r in (rows or []) if isinstance(r, dict))
                t = end + 1
                if t < now_ms:
                    sleep(0.25)
            return rows_all
        rows = part('peak', income_rows)
        if rows is not None:
            out['peak_equity'] = peak_from_income(out['equity'], out['unrealized'] or 0.0, rows)
    if cfg.get('net_pnl_since') and out.get('ok', True) is not None:
        # 从帐户开始日期起的净实现结果 - 仅在内存中（不写入任何地方）：
        # REALIZED_PNL + 佣金 + 资金，不考虑转账。外面只有标志可见（参见 public_signals）。
        lo = parse_date_ms(cfg.get('count_trades_since', ''))

        def net_rows():
            rows_all, t = [], lo
            while t < now_ms:
                end = min(t + 7 * DAY_MS - 1, now_ms)
                rows = client.get('/openApi/swap/v2/user/income', {'startTime': t, 'endTime': end, 'limit': 1000})
                rows_all.extend(r for r in (rows or []) if isinstance(r, dict))
                t = end + 1
                if t < now_ms:
                    sleep(0.25)
            return rows_all
        rows = part('net_pnl', net_rows) if lo else None
        if rows is not None:
            out['net_pnl_since'] = sum(_f(r.get('income')) for r in rows
                                       if r.get('incomeType') in ('REALIZED_PNL', 'TRADING_FEE', 'FUNDING_FEE'))
    good = [k for k, v in out['parts'].items() if v == 'ok']
    out['ok'] = bool(good)
    bad = {k: v for k, v in out['parts'].items() if v != 'ok'}
    if bad:
        out['reason'] = ', '.join(f'{k}: {v}' for k, v in sorted(bad.items()))
    return out


def status_line(snap):
    """Safe string for public log: no values."""
    if snap.get('ok') and not snap.get('reason'):
        return 'account: ok'
    if snap.get('ok'):
        return f"account: partial ({snap['reason']})"
    return f"account: unavailable ({snap.get('reason')})"
