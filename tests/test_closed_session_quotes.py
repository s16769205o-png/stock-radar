"""Regression tests for the Dec 4 mixed-date scheduled scan."""
import io
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from unittest.mock import Mock, patch

import pandas as pd

import radar
from trading_sessions import recent_sessions


SCAN = datetime.fromisoformat('2026-12-04T09:41:55+08:00')
TARGET = '2026-12-03'


def bars(market, day):
    dates = pd.to_datetime(recent_sessions(market, day, 85))
    return pd.DataFrame({'Close': 100.0, 'Volume': 1000}, index=dates)


class ClosedSessionQuoteTests(unittest.TestCase):
    def test_mixed_date_morning_scan_excludes_intraday_and_retries_stale_us(self):
        # Replicate the provider returning an extra TW intraday candle and US
        # candles through the day before the latest finished session.
        tw_bars = bars('台股', '2026-12-04')
        tw_bars.iloc[-1, tw_bars.columns.get_loc('Close')] = 900
        stale_us = bars('美股', '2026-12-02')
        current_us = bars('美股', TARGET)
        windows = []
        retries_start = radar.quote_range(TARGET, retry=True)['start']

        def quote(symbol, window):
            windows.append((symbol, window['start'], window['end']))
            if symbol.endswith('.TW'):
                return tw_bars
            return current_us if window['start'] == retries_start else stale_us

        def download(tickers, **window):
            return pd.concat({symbol: quote(symbol, window) for symbol in tickers}, axis=1)

        with (patch.object(radar.yf, 'download', side_effect=download),
              patch.object(radar.yf, 'Ticker', side_effect=lambda s:
                           Mock(history=lambda **window: quote(s, window))),
              patch.object(radar.time, 'sleep') as sleep,
              redirect_stdout(io.StringIO()) as log):
            rows, errors, histories, benchmarks, _ = radar.load_completed_quotes(SCAN)

        self.assertEqual(errors, [])
        self.assertEqual(len(rows), 100)
        self.assertEqual({row['交易日期'] for row in rows}, {TARGET})
        self.assertEqual({row['調整收盤價'] for row in rows}, {100.0})
        self.assertEqual({frame.index[-1].date().isoformat()
                          for frame in (*histories.values(), *benchmarks.values())}, {TARGET})
        self.assertEqual({end for _, _, end in windows}, {'2026-12-04'})
        self.assertIn('台股 2026-12-03：下載 50/50，同日 50/50', log.getvalue())
        self.assertIn('美股 2026-12-03：下載 50/50，同日 0/50', log.getvalue())
        self.assertEqual([c.args[0] for c in sleep.call_args_list].count(20), 1)

    def test_persistent_missing_close_cannot_reach_publication(self):
        us_stale = bars('美股', '2026-12-02')
        tw_complete = bars('台股', TARGET)
        def quote(symbol):
            return tw_complete if symbol.endswith('.TW') else us_stale

        with (patch.object(radar, 'datetime') as clock,
              patch.object(radar.yf, 'download', side_effect=lambda tickers, **_:
                           pd.concat({s: quote(s) for s in tickers}, axis=1)),
              patch.object(radar.yf, 'Ticker', side_effect=lambda s:
                           Mock(history=Mock(return_value=quote(s)))),
              patch.object(radar.time, 'sleep') as sleep,
              patch.object(radar, 'publish_verified_report') as publish,
              patch.object(radar, 'persist') as persist,
              patch.object(radar, 'render') as render,
              redirect_stdout(io.StringIO())):
            clock.now.return_value = SCAN
            with self.assertRaisesRegex(radar.MarketQuotesNotReady, '美股'):
                radar.main()
        self.assertEqual([c.args[0] for c in sleep.call_args_list].count(20), 1)
        persist.assert_not_called()
        render.assert_not_called()
        publish.assert_not_called()

    def test_each_market_requests_its_own_exchange_session(self):
        now = datetime.fromisoformat('2026-12-04T16:40:00+08:00')
        with (patch.object(radar, 'latest_snapshot', return_value=([], [], {})) as snapshot,
              patch.object(radar.yf, 'Ticker') as ticker,
              patch.object(radar, 'require_complete_markets')):
            ticker.return_value.history.side_effect = [
                bars('台股', '2026-12-04'), bars('美股', TARGET)]
            radar.load_completed_quotes(now)
        snapshot.assert_called_once_with({'台股': '2026-12-04', '美股': TARGET}, retry=False)
        self.assertEqual([c.kwargs['end'] for c in ticker.return_value.history.call_args_list],
                         ['2026-12-05', '2026-12-04'])
