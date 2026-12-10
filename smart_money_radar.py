"""SMART MONEY RADAR V1: publicly observed derivatives + technical confluence.

Only native BingX public OHLCV, Open Interest and premiumIndex snapshots.
It does NOT identify traders, insiders, wallets or exchange deposit owners.
No future observation may retroactively label a closed 15m candle.
On-chain entity feed is NOT CONNECTED: no on-chain or combined three-source
claims until attributed public transfers are independently ingested/verified.
No account credentials, order endpoints or real-money order logic.
"""
from math import isfinite
from vwap_trend_modes import VWAP_LONG, VWAP_SHORT
from smc_probes import NAMES as SMC_SHORT_NAMES

VERSION = "SMART_MONEY_RADAR_DERIV_V1_FROZEN"
STEP = 900_000
HOUR = 3_600_000
SHORT = "SMR_DERIV_SHORT_15M"
LONG = "SMR_DERIV_LONG_15M"
NAMES = (SHORT, LONG)
TECH_NAMES = (VWAP_LONG, VWAP_SHORT) + SMC_SHORT_NAMES
CORE = ("BTC", "ETH", "SOL", "XRP", "DOGE", "AVAX",
        "LINK", "SUI", "NEAR", "OP", "AAVE", "SEI")
FUNDING_ENDPOINT = "https://open-api.bingx.com/openApi/swap/v2/quote/premiumIndex"
MIN_OI_CHANGE = .015  # 1.5% of base-asset open interest over a sampled interval.
MIN_ABS_FUNDING = .0002  # 2 basis points; latest updated, not prediction.
MIN_PRICE_CHANGE = .006
MIN_LAST_VOLUME_RATIO = 1.2
NO_CHAIN = "ONCHAIN_PROVIDER_NOT_CONNECTED"


def _num(value):
    if isinstance(value, bool):
        raise ValueError("boolean is not numeric")
    v = float(value)
    if not isfinite(v):
        raise ValueError("nonfinite number")
    return v


def parse_premium_index(payload, now_ms, symbols=CORE):
    """Strict public BingX response; no implied funding settlement forecast."""
    if (not isinstance(payload, dict) or
            str(payload.get("code", "0")) not in ("0", "00000")):
        raise ValueError("invalid BingX premiumIndex API response")
    rows = payload.get("data")
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        raise ValueError("invalid premiumIndex data array")
    wanted = set(symbols)
    out = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get("symbol")
        if not isinstance(name, str) or not name.endswith("-USDT"):
            continue
        symbol = name[:-5]
        if symbol not in wanted:
            continue
        try:
            mark = _num(row["markPrice"])
            index = _num(row["indexPrice"])
            rate = _num(row["lastFundingRate"])
            exchange_ts = int(row["updateTime"])
            if 0 < exchange_ts < 100_000_000_000:
                exchange_ts *= 1000
            if not (mark > 0 and index > 0 and abs(rate) <= .1):
                continue
            # Last updated/settled funding can be up to 8h old.
            # This is not a predicted funding rate.
            if not (0 < exchange_ts <= now_ms + 15000 and
                    now_ms - exchange_ts <= 12 * HOUR):
                continue
        except (ValueError, TypeError, KeyError, OverflowError):
            continue
        out[symbol] = {
            "source": "BingX",
            "observed_ms": now_ms,
            "exchange_update_ms": exchange_ts,
            "last_rate_age_ms_at_collection": now_ms - exchange_ts,
            "last_funding_rate": rate,
            "mark_price": mark,
            "index_price": index,
            "meaning": "latest_updated_rate_not_future_rate",
        }
    return out


def premium_response_diagnostics(payload, now_ms, symbols=CORE):
    """Report safe public response shape, not credentials or raw payload."""
    data = payload.get("data") if isinstance(payload, dict) else None
    rows = [data] if isinstance(data, dict) else data if isinstance(data, list) else []
    watched = {symbol+"-USDT" for symbol in symbols}
    matches = [r for r in rows if isinstance(r, dict) and r.get("symbol") in watched]
    example = matches[0] if matches else next((r for r in rows if isinstance(r, dict)), {})
    try:
        event=int(example.get("updateTime"))
        if 0 < event < 100_000_000_000:event *= 1000
        age_hours=round((now_ms-event)/HOUR,2)
    except (ValueError, TypeError):
        age_hours=None
    return {"response_shape":type(data).__name__,"all_rows":len(rows),
            "watched_symbols_present":len(matches),
            "sample_public_fields":sorted(example.keys())[:20],
            "sample_update_age_hours":age_hours,
            "sample_rate_field_present":"lastFundingRate" in example,
            "no_private_fields_logged":True}


def record_funding(state, samples, now_ms):
    """Immutable time-stamped samples; reject duplicate and time reversals."""
    history = state.setdefault("smr_funding_history", {})
    kept = 0
    for symbol, sample in samples.items():
        if sample.get("source") != "BingX" or sample.get("observed_ms") != now_ms:
            continue
        rows = history.setdefault(symbol, [])
        if rows and rows[-1]["observed_ms"] >= now_ms:
            continue
        rows.append(sample)
        history[symbol] = [r for r in rows if r["observed_ms"] >= now_ms - 48 * HOUR][-210:]
        kept += 1
    return kept


def _closed_15m(symbol, market, cutoff_ms):
    bars = market.get((symbol, "15m")) or []
    historical = [b for b in bars if isinstance(b.get("t"), int)
                  and b["t"] + STEP <= cutoff_ms]
    if len(historical) < 31 or historical[-1]["t"] + STEP != cutoff_ms:
        return []
    tail = historical[-31:]
    if any(tail[i]["t"] - tail[i-1]["t"] != STEP
           for i in range(1, len(tail))):
        return []
    return historical


def _asof_oi(symbol, state, cutoff_ms):
    raw = state.get("oi_history", {}).get(symbol, [])
    valid = sorted(
        (r for r in raw
         if isinstance(r, dict)
         and r.get("source") == "BingX"
         and isinstance(r.get("observed_ms"), int)
         and isinstance(r.get("exchange_ms"), int)
         and cutoff_ms - 90 * 60_000 <= r["observed_ms"] <= cutoff_ms
         and 0 <= r["observed_ms"] - r["exchange_ms"] <= 5 * 60_000
         and isinstance(r.get("open_interest_base"), (int, float))
         and isfinite(r["open_interest_base"]) and r["open_interest_base"] > 0),
        key=lambda x: x["observed_ms"]
    )
    if len(valid) < 2:
        return None
    # Use oldest and newest observed samples, not a cherry-picked pair.
    first, last = valid[0], valid[-1]
    if not (10 * 60_000 <= last["observed_ms"]-first["observed_ms"]
            <= 90 * 60_000 and cutoff_ms-last["observed_ms"] <= 35*60_000):
        return None
    return first, last


def _asof_funding(symbol, state, cutoff_ms):
    valid = [
        s for s in state.get("smr_funding_history", {}).get(symbol, [])
        if isinstance(s, dict) and s.get("source") == "BingX"
        and isinstance(s.get("observed_ms"), int)
        and cutoff_ms - 60*60_000 <= s["observed_ms"] <= cutoff_ms
        and isinstance(s.get("exchange_update_ms"), int)
        and s["exchange_update_ms"] <= s["observed_ms"] + 15_000
        and isinstance(s.get("last_funding_rate"), (int, float))
        and isfinite(s["last_funding_rate"])]
    return max(valid, key=lambda x: x["observed_ms"]) if valid else None


def evaluate(symbol, market, state, cutoff_ms):
    """Return frozen as-of-15m-close indicators. Never read current OI."""
    base = {"version": VERSION, "source": "BingX", "symbol": symbol,
            "cutoff_ms": cutoff_ms, "paper_only": True,
            "live_allowed": False, "onchain_status": NO_CHAIN,
            "onchain_confirmed": False, "future_data_used": False,
            "status": "UNVERIFIED", "side": None}
    if not isinstance(cutoff_ms, int) or cutoff_ms % STEP:
        return {**base, "reason": "INVALID_SIGNAL_CUTOFF"}
    bars = _closed_15m(symbol, market, cutoff_ms)
    if not bars:
        return {**base, "reason": "NO_CLOSED_NATIVE_15M_HISTORY"}
    pair = _asof_oi(symbol, state, cutoff_ms)
    if pair is None:
        return {**base, "reason": "INSUFFICIENT_PRE_CUTOFF_OI_SAMPLES"}
    funding = _asof_funding(symbol, state, cutoff_ms)
    if funding is None:
        return {**base, "reason": "INSUFFICIENT_PRE_CUTOFF_FUNDING_SAMPLES"}
    first, last = pair
    reference = [r for r in bars if r["t"] + STEP <= first["observed_ms"]]
    if not reference:
        return {**base, "reason": "NO_PRE_OI_REFERENCE_PRICE"}
    prev_vol = sum(r["v"] for r in bars[-21:-1]) / 20
    if prev_vol <= 0:
        return {**base, "reason": "NO_VOLUME_BASELINE"}
    oi_change = last["open_interest_base"] / first["open_interest_base"] - 1
    price_change = bars[-1]["c"] / reference[-1]["c"] - 1
    volume_ratio = bars[-1]["v"] / prev_vol
    funding_rate = funding["last_funding_rate"]
    enough_oi = oi_change >= MIN_OI_CHANGE
    enough_vol = volume_ratio >= MIN_LAST_VOLUME_RATIO
    bear = (enough_oi and enough_vol and price_change <= -MIN_PRICE_CHANGE
            and funding_rate >= MIN_ABS_FUNDING)
    bull = (enough_oi and enough_vol and price_change >= MIN_PRICE_CHANGE
            and funding_rate <= -MIN_ABS_FUNDING)
    side = "SHORT" if bear else "LONG" if bull else None
    return {
        **base, "status": "DERIV_ANOMALY" if side else "NO_QUALIFYING_ANOMALY",
        "side": side, "reason": None if side else "FROZEN_THRESHOLDS_NOT_MET",
        "oi_change_pct": round(oi_change*100, 4),
        "price_change_pct": round(price_change*100, 4),
        "last_15m_volume_ratio": round(volume_ratio, 4),
        "last_funding_rate": funding_rate,
        "oi_first_observed_ms": first["observed_ms"],
        "oi_last_observed_ms": last["observed_ms"],
        "funding_observed_ms": funding["observed_ms"],
        "funding_exchange_update_ms": funding["exchange_update_ms"],
        "price_reference_closed_ms": reference[-1]["t"] + STEP,
        "funding_is_not_predicted_rate": True,
        "oi_is_total_base_contracts_not_whale_identity": True,
    }


def candidates(symbol, market, state):
    """Standalone derivatives-only PAPER arms. Entries AFTER detection only."""
    statuses = {name: "INSUFFICIENT_OBSERVATIONS" for name in NAMES}
    bars = market.get((symbol, "15m")) or []
    if symbol not in CORE or not bars:
        return [], statuses
    cutoff = bars[-1]["t"] + STEP
    e = evaluate(symbol, market, state, cutoff)
    if e["status"] == "UNVERIFIED":
        return [], statuses
    statuses = {name: "CHECKED_NO_SIGNAL" for name in NAMES}
    if e["status"] != "DERIV_ANOMALY":
        return [], statuses
    side = e["side"]
    name = SHORT if side == "SHORT" else LONG
    r = bars[-1]
    close = r["c"]
    recent = [max(x["h"]-x["l"], abs(x["h"]-bars[i-1]["c"]),
                  abs(x["l"]-bars[i-1]["c"]))
              for i, x in enumerate(bars) if i >= len(bars)-14 and i > 0]
    if len(recent) != 14 or any(not isfinite(z) for z in recent):
        return [], statuses
    a = sum(recent)/14
    risk = max(1.6*a, close*.004)
    if not (close > 0 and .004 <= risk / close <= .06):
        return [], statuses
    stop = close+risk if side == "SHORT" else close-risk
    take = close-2*risk if side == "SHORT" else close+2*risk
    if min(take,stop) <= 0:
        return [], statuses
    setup = {"symbol": symbol, "source": "BingX", "frame": "15m",
             "side": side, "strategy": name, "signal_open_ms": r["t"],
             "reference_close": close, "stop": stop, "take": take,
             "radar_version": VERSION, "radar_evidence": e,
             "live_allowed": False}
    statuses[name] = "CANDIDATE"
    return [setup], statuses


def technical_label(candidate, market, state):
    """Shadow cross-confirmation of VWAP/SMC; never override original PAPER."""
    model = candidate.get("strategy")
    if model not in TECH_NAMES:
        return {"status": "NOT_TECHNICAL_SCOPE", "version": VERSION,
                "live_allowed": False}
    t = candidate.get("signal_open_ms")
    tf = candidate.get("frame")
    step = {"15m": STEP}.get(tf)
    if not isinstance(t, int) or not step or candidate.get("source") != "BingX":
        return {"status": "UNVERIFIED", "version": VERSION,
                "live_allowed": False}
    e = evaluate(candidate["symbol"], market, state, t+step)
    status = ("DERIV_PLUS_VWAP_SMC" if e["status"]=="DERIV_ANOMALY"
              and e["side"]==candidate.get("side") else
              "OPPOSITE_DERIV_DIRECTION" if e["status"]=="DERIV_ANOMALY"
              else "INSUFFICIENT_DERIV_DATA" if e["status"]=="UNVERIFIED"
              else "NO_DERIV_ANOMALY")
    return {"status": status, "version": VERSION,
            "technical_strategy": model, "signal_close_ms": t+step,
            "derivatives": e, "onchain_status": NO_CHAIN,
            "onchain_confirmed": False, "three_source_confluence": False,
            "future_data_used": False, "live_allowed": False}
