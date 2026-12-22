import io
import json
import sys
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from mean_reversion_next_orders import (
    calendar_rows,
    fetch_earnings_for_sessions,
    latest_signal,
    next_trading_sessions,
    render_orders,
    select_orders,
    screened_orders,
    session_dates,
)


class JsonResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class NextOrdersTests(unittest.TestCase):
    def test_dated_empty_calendar_and_bad_responses(self):
        payload = {"data": {"asOf": "Tue, Dec 29, 2026", "headers": None, "rows": None},
                   "status": {"rCode": 200}, "message": None}
        date = "2026-12-29"
        self.assertEqual(calendar_rows(payload, date), [])
        for bad in [dict(payload, status={"rCode": 500}), dict(payload, message="failed"),
                    dict(payload, data=None), dict(payload, data={"rows": None}),
                    dict(payload, data={"asOf": date, "headers": None}),
                    dict(payload, data={"rows": [{}]})]:
            with self.assertRaises(ValueError):
                calendar_rows(bad, date)
        with self.assertRaises(ValueError):
            calendar_rows(payload, "2026-12-28")

    def test_exit_only_never_contacts_nasdaq(self):
        day = pd.DataFrame([dict(ticker='AAA', close=90., qpi=.3, ibs=.92,
                                 entry_signal=False, exit_signal=True)]).set_index('ticker')
        positions = pd.DataFrame([dict(ticker='AAA', side='long', entry_date='2026-12-10', shares=10.)])
        with patch('mean_reversion_next_orders.fetch_earnings_for_sessions') as fetch:
            args = (day, positions, 100., pd.Timestamp('2026-12-21'), pd.Timestamp('2026-12-22'), .0005, None)
            orders, excluded, _ = screened_orders(*args)
            self.assertEqual([(o['action'], o['ticker']) for o in orders], [('Exit','AAA')])
            self.assertEqual(excluded, {})
            day.loc['AAA', 'exit_signal'] = False
            self.assertEqual(screened_orders(*args)[0], [])
            fetch.assert_not_called()

    def test_buys_require_verified_calendar(self):
        day = pd.DataFrame([dict(ticker=t, close=90., qpi=q, ibs=.04, entry_signal=True, exit_signal=False)
                            for t,q in [('AAA',.01), ('BBB',.02)]]).set_index('ticker')
        positions = pd.DataFrame(columns=['ticker','side','entry_date','shares'])
        args = (day, positions, 1000., pd.Timestamp('2026-12-21'), pd.Timestamp('2026-12-22'), .0005, None)
        with patch('mean_reversion_next_orders.fetch_earnings_for_sessions') as fetch:
            fetch.return_value = {'AAA':'2026-12-23'}
            orders, excluded, sessions = screened_orders(*args)
            self.assertEqual(len(sessions), 5)
            self.assertEqual(excluded, fetch.return_value)
            self.assertEqual([o['ticker'] for o in orders], ['BBB'])
            fetch.side_effect = RuntimeError('unavailable')
            with self.assertRaisesRegex(RuntimeError, 'unavailable'):
                screened_orders(*args)

    def test_calendar_weekend_holiday_and_preclose(self):
        self.assertEqual(tuple(str(d.date()) for d in session_dates("2026-09-04T17:00:00-04:00")), ("2026-09-04", "2026-09-08"))
        self.assertEqual(tuple(str(d.date()) for d in session_dates("2026-09-08T15:00:00-04:00")), ("2026-09-04", "2026-09-08"))
        self.assertEqual(tuple(str(d.date()) for d in session_dates("2026-09-08T17:00:00-04:00")), ("2026-09-08", "2026-09-09"))

    def test_exits_free_slots_and_rank_entries(self):
        day = pd.DataFrame([
            dict(ticker=t, close=100., qpi=q, ibs=.05, entry_signal=e, exit_signal=x)
            for t,q,e,x in [('A',.1,False,True),('B',.1,True,False),('C',.1,False,False),('D',.1,False,False),('E',.1,False,False),('F',.2,True,False),('G',.1,True,False)]
        ]).set_index('ticker')
        positions = pd.DataFrame([dict(ticker=t,side='long',entry_date='2026-09-01',shares=20.) for t in 'ABCDE'])
        orders = select_orders(day, positions, 0., pd.Timestamp('2026-09-09'))
        self.assertEqual([(o['action'],o['ticker']) for o in orders], [('Exit','A'),('Buy','G')])
        self.assertLessEqual(orders[1]['estimated_notional']*1.0005, 2000*.9995+1e-8)
        day.loc['A','exit_signal'] = False
        self.assertEqual(select_orders(day, positions, 0., pd.Timestamp('2026-09-09')), [])
        with self.assertRaises(ValueError):
            select_orders(day.drop('A'), positions, 0., pd.Timestamp('2026-09-09'))

    def test_earnings_exclusions_replace_entries_without_changing_exits(self):
        day = pd.DataFrame([
            dict(ticker=t, close=100., qpi=q, ibs=.05, entry_signal=e, exit_signal=x)
            for t,q,e,x in [('WM',.1,False,True),('BAX',.1,False,True),
                            ('KEEP1',.1,False,False),('KEEP2',.1,False,False),
                            ('KEEP3',.1,False,False),('DDOG',0.,True,False),
                            ('AMD',.001,True,False),('NTAP',.004,True,False),
                            ('DELL',.005,True,False)]
        ]).set_index('ticker')
        positions = pd.DataFrame([dict(ticker=t,side='long',entry_date='2026-10-30',shares=20.)
                                  for t in ['WM','BAX','KEEP1','KEEP2','KEEP3']])
        orders = select_orders(day, positions, 100., pd.Timestamp('2026-11-03'),
                               excluded_entries={'DDOG','AMD'})
        self.assertEqual([(o['action'],o['ticker']) for o in orders],
                         [('Exit','WM'),('Exit','BAX'),('Buy','NTAP'),('Buy','DELL')])
        self.assertTrue(all(o['estimated_notional']/o['reference_close'] == o['shares']
                            for o in orders))

    def test_next_five_sessions_and_earnings_calendar(self):
        sessions = next_trading_sessions(pd.Timestamp('2026-10-30'), count=5)
        self.assertEqual([str(date.date()) for date in sessions],
                         ['2026-11-02', '2026-11-03', '2026-11-04', '2026-11-05', '2026-11-06'])

        def opener(request, timeout):
            date = request.full_url.rsplit('=', 1)[-1]
            rows = [{'symbol': 'AMD'}] if date == '2026-11-03' else []
            return JsonResponse(json.dumps({'data': {'rows': rows}}).encode())

        self.assertEqual(fetch_earnings_for_sessions(sessions, opener), {'AMD': '2026-11-03'})

        def bad_opener(request, timeout):
            return JsonResponse(json.dumps({'data': None}).encode())

        with self.assertRaises(RuntimeError):
            fetch_earnings_for_sessions(sessions[:1], bad_opener)

    def test_stale_orders_and_no_future_fills(self):
        payload = dict(signal_date='2026-09-08',execution_date='2026-09-09',orders=[])
        self.assertIn('No orders for this session', render_orders(payload, pd.Timestamp('2026-09-08')))
        with self.assertRaises(ValueError):
            render_orders(payload,pd.Timestamp('2026-09-09'))

    def test_latest_formulas_match_production_engine(self):
        sys.path.insert(0, 'C:/junk/stocks/RevMurphy')
        import config
        from signals import prepare_ticker_frame
        cfg = SimpleNamespace(**{k:v for k,v in vars(config).items() if k.isupper()})
        rng = np.random.default_rng(71)
        close = 100*np.exp(np.cumsum(rng.normal(0,.015,820)))
        bars = pd.DataFrame(dict(date=pd.bdate_range('2020-01-01',periods=820),close=close,high=close*1.01,low=close*.985,volume=rng.integers(1000,10000,820)))
        expected = prepare_ticker_frame('TEST',bars).iloc[-1]
        actual = latest_signal(bars,cfg)
        for column in ('qpi','ibs','rsi2','close'):
            self.assertAlmostEqual(actual[column],expected[column],places=12)
        for column in ('entry_signal','exit_signal'):
            self.assertEqual(actual[column],expected[column])


if __name__ == '__main__':
    unittest.main()
