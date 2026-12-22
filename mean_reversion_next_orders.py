"""Next-session long-only MOO orders from completed cached bars, never future fills."""
import argparse
import html
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd


def session_dates(now=None):
    import pandas_market_calendars as mcal
    now = pd.Timestamp(now) if now is not None else pd.Timestamp.now(tz="America/New_York")
    if now.tzinfo is None:
        raise ValueError("The current time must include a timezone")
    schedule = mcal.get_calendar("NYSE").schedule(
        start_date=(now - pd.Timedelta(days=14)).date(),
        end_date=(now + pd.Timedelta(days=14)).date())
    completed = schedule.loc[schedule.market_close <= now].index[-1]
    execution = schedule.index[schedule.index > completed][0]
    return completed, execution


def latest_signal(bars, cfg):
    """Same indicator formulas as RevMurphy; calculate rolling ranks only at the last bar."""
    from indicators import rsi
    bars = bars.sort_values("date").reset_index(drop=True)
    close = bars.close
    row = bars.iloc[-1]
    returns = close.pct_change(cfg.QPI_RETURN_DAYS)
    prior = returns.shift(1).tail(cfg.QPI_LOOKBACK_DAYS)
    qpi = float((prior <= returns.iloc[-1]).mean()) if len(prior) == cfg.QPI_LOOKBACK_DAYS and prior.notna().all() and pd.notna(returns.iloc[-1]) else np.nan
    span = row.high - row.low
    ibs = float(np.clip((row.close - row.low) / span, 0, 1)) if span else np.nan
    rsi2 = float(rsi(close, cfg.RSI_LOOKBACK_DAYS).iloc[-1])
    volume_max = bars.volume.shift(1).rolling(cfg.VOLUME_FILTER_LOOKBACK_DAYS, min_periods=cfg.VOLUME_FILTER_LOOKBACK_DAYS).max().iloc[-1]
    volume_skip = cfg.USE_VOLUME_FILTER and pd.notna(volume_max) and row.volume > volume_max
    prior_daily = close.pct_change().shift(1).tail(cfg.CVAR_LOOKBACK_DAYS)
    cvar = prior_daily.nsmallest(max(1, int(np.ceil(len(prior_daily) * cfg.CVAR_TAIL_FRACTION)))).mean() if len(prior_daily) == cfg.CVAR_LOOKBACK_DAYS and prior_daily.notna().all() else np.nan
    cvar_skip = cfg.USE_CVAR_FILTER and (pd.isna(cvar) or cvar < cfg.MIN_CVAR_5PCT)
    entry = (close.pct_change(cfg.DROP_LOOKBACK_DAYS).iloc[-1] < cfg.DROP_THRESHOLD
             and qpi < cfg.QPI_THRESHOLD
             and row.close > close.rolling(cfg.SMA_LOOKBACK_DAYS, min_periods=cfg.SMA_LOOKBACK_DAYS).mean().iloc[-1]
             and ibs < cfg.ENTRY_IBS_THRESHOLD and not volume_skip and not cvar_skip)
    return dict(close=float(row.close), qpi=qpi, ibs=ibs, rsi2=rsi2,
                entry_signal=bool(entry), exit_signal=bool(ibs > cfg.EXIT_IBS_THRESHOLD or rsi2 > cfg.EXIT_RSI2_THRESHOLD))


NASDAQ_EARNINGS_URL = "https://api.nasdaq.com/api/calendar/earnings"


def next_trading_sessions(signal_date, count=5):
    import pandas_market_calendars as mcal
    signal_date = pd.Timestamp(signal_date).normalize()
    schedule = mcal.get_calendar("NYSE").schedule(
        start_date=(signal_date + pd.Timedelta(days=1)).date(),
        end_date=(signal_date + pd.Timedelta(days=20)).date())
    sessions = schedule.index[:count]
    if len(sessions) != count:
        raise ValueError(f"Could not resolve the next {count} NYSE sessions")
    return sessions


def calendar_rows(payload, date):
    """Nasdaq can return explicit null headers and rows for a dated empty day."""
    data = payload.get("data")
    status = payload.get("status", {})
    if (not isinstance(data, dict) or not isinstance(status, dict)
            or status.get("rCode", 200) != 200 or status.get("bCodeMessage")
            or status.get("developerMessage") or payload.get("message")):
        raise ValueError(f"Nasdaq calendar error for {date}")
    expected = pd.Timestamp(date)
    if "asOf" in data and pd.Timestamp(data["asOf"]) != expected:
        raise ValueError(f"Nasdaq returned the wrong calendar date for {date}")
    rows = data.get("rows")
    if (rows is None and "rows" in data and "headers" in data
            and data["headers"] is None and data.get("asOf") and status.get("rCode") == 200):
        print(f"Nasdaq reports no earnings rows for {date}")
        return []
    if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not str(row.get("symbol") or "").strip() for row in rows):
        raise ValueError(f"Invalid Nasdaq calendar rows for {date}")
    return rows


def fetch_earnings_for_sessions(sessions, opener=urllib.request.urlopen, *, snapshot=None):
    """Return ticker -> earnings date from Nasdaq; raise if any session is unavailable."""
    earnings = {}
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://www.nasdaq.com",
        "Referer": "https://www.nasdaq.com/",
    }
    for session in sessions:
        date = pd.Timestamp(session).strftime("%Y-%m-%d")
        url = NASDAQ_EARNINGS_URL + "?" + urllib.parse.urlencode({"date": date})
        last_error = None
        for attempt in range(3):
            try:
                request = urllib.request.Request(url, headers=headers)
                with opener(request, timeout=30) as response:
                    payload = json.load(response)
                for row in calendar_rows(payload, date):
                    ticker = str(row.get("symbol", "")).strip().upper()
                    if ticker:
                        earnings.setdefault(ticker, date)
                if snapshot is not None:
                    snapshot[date] = payload
                last_error = None
                break
            except Exception as error:
                last_error = error
                print(f"Nasdaq calendar {date}, attempt {attempt + 1}/3: {type(error).__name__}: {error}")
                if attempt < 2:
                    time.sleep(2 ** attempt)
        if last_error is not None:
            raise RuntimeError(f"Could not verify Nasdaq earnings for {date}: {last_error}")
    return earnings


def select_orders(day, positions, cash, execution, cost_rate=.0005, max_hold_days=None,
                  excluded_entries=()):
    if len(positions) > 5 or (not positions.empty and not positions.side.eq("long").all()):
        raise ValueError("Expected the production long-only five-position portfolio")
    missing = set(positions.ticker) - set(day.index)
    if missing:
        raise ValueError(f"Missing current bars for held positions: {sorted(missing)}")
    orders, retained = [], []
    for pos in positions.itertuples():
        row = day.loc[pos.ticker]
        aged = max_hold_days is not None and (execution - pd.Timestamp(pos.entry_date)).days >= max_hold_days
        if execution > pd.Timestamp(pos.entry_date) and (row.exit_signal or aged):
            proceeds = float(pos.shares * row.close)
            cash += proceeds * (1 - cost_rate)
            orders.append(dict(action="Exit", ticker=pos.ticker, shares=float(pos.shares),
                               estimated_notional=proceeds, reference_close=float(row.close),
                               reason="Maximum holding period" if aged else "Exit signal"))
        else:
            retained.append(pos)
    equity = cash + sum(pos.shares * day.loc[pos.ticker, "close"] for pos in retained)
    held = {pos.ticker for pos in retained}
    candidates = day.loc[day.entry_signal & ~day.index.isin(held) & ~day.index.isin(excluded_entries)].sort_values(["qpi", "ibs"]).head(5-len(retained))
    for ticker, row in candidates.iterrows():
        notional = min(equity / 5, cash / (1 + cost_rate))
        if notional <= 0:
            continue
        cash -= notional * (1 + cost_rate)
        orders.append(dict(action="Buy", ticker=ticker, shares=float(notional / row.close),
                           estimated_notional=float(notional), reference_close=float(row.close),
                           reason="Ranked entry signal"))
    return orders


def screened_orders(day, positions, cash, signal_date, execution, cost_rate, max_hold_days, snapshot=None):
    """Only require a verified calendar when a buy could actually be sent."""
    args = (day, positions, cash, execution, cost_rate, max_hold_days)
    provisional = select_orders(*args)
    if not any(order["action"] == "Buy" for order in provisional):
        print("No executable buys. No earnings lookup required.")
        return provisional, {}, ()
    sessions = next_trading_sessions(signal_date, count=5)
    print(f"Checking Nasdaq earnings from {sessions[0]:%Y-%m-%d} through {sessions[-1]:%Y-%m-%d}")
    earnings = fetch_earnings_for_sessions(sessions, snapshot=snapshot)
    # Screen every candidate, including lower-ranked replacements.
    excluded = {t: earnings[t] for t in sorted(day.index[day.entry_signal]) if t in earnings}
    return select_orders(*args, excluded_entries=excluded), excluded, sessions


def save_calendar(source, signal_date, sessions, snapshot):
    dates = [d.strftime("%Y-%m-%d") for d in sessions]
    if len(dates) != 5 or sorted(snapshot) != dates:
        raise ValueError("Incomplete earnings calendar")
    for date in dates:
        calendar_rows(snapshot[date], date)
    directory = source / "verified_earnings"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{dates[0]}.json"
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps({"signal_date": str(signal_date.date()), "sessions": snapshot}),
                    encoding="utf-8")
    temp.replace(path)


def render_orders(payload, results_through):
    signal = pd.Timestamp(payload["signal_date"])
    execution = pd.Timestamp(payload["execution_date"])
    if signal != pd.Timestamp(results_through).normalize() or execution <= signal:
        raise ValueError("Next-session orders do not match the backtest reporting date")
    rows = []
    for order in payload["orders"]:
        quantity = f'{order["shares"]:,.2f}' if order["action"] == "Exit" else f'~{order["shares"]:,.2f}'
        rows.append(f'<tr><td>{html.escape(order["action"])}</td><td>{html.escape(order["ticker"])}</td>'
                    f'<td>{quantity}</td><td>${order["estimated_notional"]:,.0f}</td>'
                    f'<td>${order["reference_close"]:,.2f}</td><td>Pending market open</td></tr>')
    if not rows:
        rows = ['<tr><td colspan="6">No orders for this session; retain current positions.</td></tr>']
    entry_note = payload.get("entry_filter_note", "")
    entry_note = ('<p class="subtle">' + html.escape(entry_note) + '</p>') if entry_note else ''
    stale = payload.get("excluded_stale_tickers", [])
    coverage = ('<p class="subtle">Excluded from new entries because their latest bars are older than the signal date: '
                + html.escape(', '.join(stale)) + '.</p>') if stale else ''
    return (f'<p class="subtle">Signal date: {signal:%Y-%m-%d} (completed close) · MOO execution date: {execution:%Y-%m-%d}.</p>'
            '<p class="subtle">Exits execute before new entries. Buy quantities and values are estimates using the signal-day close and 5 bps per side. '
            'Actual sizing depends on opening equity, available cash, and opening prices. Fill prices are not yet known.</p>'
            + entry_note + coverage + '<div class="table-wrap"><table data-default-position-weight="0.2"><thead><tr><th>Action</th><th>Ticker</th><th>Shares (buys estimated)</th>'
            '<th>Estimated Value</th><th>Reference Close</th><th>Execution</th></tr></thead><tbody>' + ''.join(rows) + '</tbody></table></div>')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--strategy-root", type=Path, default=Path("C:/junk/stocks/RevMurphy"))
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--price-source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.strategy_root))
    import config
    signal_date, execution = session_dates()
    equity = pd.read_csv(args.source / "equity_curve.csv", parse_dates=["date"])
    if equity.iloc[-1].date != signal_date:
        raise ValueError(f"Backtest must reach latest completed session {signal_date.date()}")
    trades = pd.read_csv(args.source / "trades.csv")
    positions = trades.loc[trades.status.eq("open")]
    # Use the exact universe included in this backtest, without another network request.
    tickers = set()
    for chunk in pd.read_csv(args.source / "all_signals.csv", usecols=["ticker"], chunksize=100000):
        tickers.update(chunk.ticker)
    rows, stale = [], []
    for ticker in sorted(tickers):
        bars = pd.read_csv(args.price_source / f"{ticker}.csv", parse_dates=["date"])
        bars = bars.loc[bars.date <= signal_date]
        if bars.empty or bars.date.max() != signal_date:
            stale.append(ticker)
            continue
        rows.append(dict(ticker=ticker, **latest_signal(bars, config)))
    if not rows:
        raise ValueError("No current signal bars")
    day = pd.DataFrame(rows).set_index("ticker")
    print(f"Loaded {len(day)} current prices, {len(positions)} holdings and {int(day.entry_signal.sum())} entry signals")
    snapshot = {}
    orders, excluded, earnings_sessions = screened_orders(
        day, positions, float(equity.iloc[-1].cash), signal_date, execution,
        config.TRANSACTION_COST_BPS / 10000, config.MAX_HOLD_DAYS, snapshot)
    payload = dict(signal_date=str(signal_date.date()), execution_date=str(execution.date()),
                   generated_at=pd.Timestamp.now(tz="UTC").isoformat(), orders=orders,
                   evaluated_tickers=len(rows), excluded_stale_tickers=stale)
    if excluded:
        details = ", ".join(f"{ticker} ({date})" for ticker, date in excluded.items())
        window = f"{earnings_sessions[0]:%Y-%m-%d} through {earnings_sessions[-1]:%Y-%m-%d}"
        payload["entry_filter_note"] = (
            f"Excluded from new entries for earnings during the next five NYSE sessions "
            f"({window}): {details}. This alert filter does not change historical backtest results.")
        payload["excluded_earnings_tickers"] = excluded
    if snapshot:
        # Only a complete, validated five-day calendar may be replayed at the next open.
        save_calendar(args.source, signal_date, earnings_sessions, snapshot)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2, allow_nan=False) + '\n', encoding="utf-8")
    print(f'Next-session MOO orders: {signal_date.date()} -> {execution.date()}; {len(orders)} orders; {len(rows)} current tickers; {len(stale)} stale tickers excluded.')


if __name__ == "__main__":
    main()
