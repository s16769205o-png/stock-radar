import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from unittest.mock import Mock, patch

import pandas as pd

import radar
import twse_benchmark
from trading_sessions import recent_sessions


PRIOR = '2026-12-02'
DAY = '2026-12-03'


def response(prior='97.30', close='99.20', change='+1.90', note='',
             ticker='0050', volume='94,145,212'):
    return io.BytesIO(json.dumps({
        'stat': 'OK', 'title': f'115年12月 {ticker} 元大台灣50 各日成交資訊',
        'fields': ['日期', '成交股數', '收盤價', '漲跌價差', '註記'],
        'data': [['115/12/02', '100', prior, '-0.60', ''],
                 ['115/12/03', volume, close, change, note]],
    }).encode())


def fixtures(adjusted=97.3, flag=0):
    dates = pd.to_datetime([PRIOR, DAY]).tz_localize('Asia/Taipei')
    raw = pd.DataFrame({
        'Close': [97.3, float('nan')], 'Adj Close': [adjusted, float('nan')],
        'Dividends': [0, flag],
    }, index=dates)
    return raw[['Adj Close']].rename(columns={'Adj Close': 'Close'}), raw


class TWSEFallbackTests(unittest.TestCase):
    def test_single_missing_close_is_verified_and_preserves_existing_series(self):
        frame, raw = fixtures()
        original = frame.copy(deep=True)
        with patch.object(twse_benchmark, 'urlopen', return_value=response()) as fetch:
            result = twse_benchmark.supplement_0050_close(frame, raw, PRIOR, DAY)
        pd.testing.assert_frame_equal(frame, original)
        self.assertAlmostEqual(result['Close'].iloc[-1], 99.2)
        self.assertEqual(result.index[-1].strftime('%Y-%m-%d'), DAY)
        self.assertIn('stockNo=0050', fetch.call_args.args[0])

    def test_unverified_basis_action_or_no_trades_fails_closed(self):
        for kwargs, adj, flag in [
            ({'change': '+2.90'}, 97.3, 0),
            ({'note': '除息'}, 97.3, 0),
            ({}, 96.0, 0),
            ({}, 97.3, 1),
            ({'ticker': '0051'}, 97.3, 0),
            ({'volume': '0'}, 97.3, 0),
            ({'close': 'NaN'}, 97.3, 0),
            ({'prior': '97.40', 'change': '+1.80'}, 97.3, 0),
        ]:
            with self.subTest(kwargs=kwargs, adj=adj, flag=flag):
                with patch.object(twse_benchmark, 'urlopen', return_value=response(**kwargs)):
                    with self.assertRaises(ValueError):
                        twse_benchmark.supplement_0050_close(*fixtures(adj, flag), PRIOR, DAY)

    def test_full_market_gate_retries_then_accepts_verified_0050_close(self):
        dates = pd.to_datetime(recent_sessions('台股', DAY, 80)).tz_localize('Asia/Taipei')
        frame = pd.DataFrame({'Close': 97.3}, index=dates)
        frame.iloc[-1, 0] = float('nan')
        raw = frame.assign(**{'Adj Close': frame['Close'], 'Dividends': 0, 'Stock Splits': 0})
        spy = pd.DataFrame({'Close': 500.0},
                           index=pd.to_datetime(recent_sessions('美股', DAY, 80)))
        rows = [{'市場': market, '股票': code, '交易日期': DAY}
                for market, codes in radar.UNIVERSE.items() for code in codes]

        def history(symbol, **kwargs):
            return spy if symbol == 'SPY' else (frame if kwargs['auto_adjust'] else raw)

        with (patch.object(radar, 'latest_snapshot', return_value=(rows, [], {})),
              patch.object(radar.yf, 'Ticker', side_effect=lambda s:
                           Mock(history=lambda **kw: history(s, **kw))),
              patch.object(twse_benchmark, 'urlopen', return_value=response()) as fetch,
              patch.object(radar.time, 'sleep') as sleep,
              redirect_stdout(io.StringIO()) as output):
            result, _, _, baseline, _ = radar.load_completed_quotes(
                datetime.fromisoformat('2026-12-04T09:42:06+08:00'))
        sleep.assert_called_once_with(20)
        fetch.assert_called_once()
        self.assertEqual(len(result), 100)
        self.assertAlmostEqual(baseline['台股']['Close'].iloc[-1], 99.2)
        self.assertIn('採臺灣證券交易所核對後的收盤價', output.getvalue())

    def test_does_not_overwrite_an_already_valid_yahoo_close(self):
        frame, raw = fixtures()
        frame.iloc[-1, 0] = 100
        with patch.object(twse_benchmark, 'urlopen', return_value=response()):
            with self.assertRaisesRegex(ValueError, '不可覆蓋'):
                twse_benchmark.supplement_0050_close(frame, raw, PRIOR, DAY)
