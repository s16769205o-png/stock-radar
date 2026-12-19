"""Bridge one missing 0050 close using a confirmed same-basis TWSE close."""
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode
import json
import math
from urllib.request import urlopen

import pandas as pd


ENDPOINT = 'https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY'
REQUIRED_FIELDS = ('日期', '成交股數', '收盤價', '漲跌價差', '註記')


def _clean_decimal(value):
    try:
        number = Decimal(str(value).strip().replace(',', ''))
    except InvalidOperation as exc:
        raise ValueError('證交所數值不是一般交易日格式') from exc
    if not number.is_finite():
        raise ValueError('證交所數值無效')
    return number


def _official_rows(month, days):
    url = ENDPOINT + '?' + urlencode(
        {'date': month.strftime('%Y%m%d'), 'stockNo': '0050', 'response': 'json'})
    with urlopen(url, timeout=10) as response:
        payload = json.load(response)
    fields = payload.get('fields', [])
    if payload.get('stat') != 'OK' or not set(REQUIRED_FIELDS).issubset(fields):
        raise ValueError('證交所缺少 0050 日成交資訊或欄位')
    title = payload.get('title', '')
    if '0050' not in title.split():
        raise ValueError('證交所資料未確認為 0050')
    wanted = {f'{d.year - 1911:03d}/{d.month:02d}/{d.day:02d}': d.isoformat()
              for d in days}
    rows = {}
    indices = [fields.index(field) for field in REQUIRED_FIELDS]
    for row in payload.get('data', []):
        if len(row) <= max(indices):
            continue
        label, volume, close, change, note = (row[index] for index in indices)
        if label not in wanted:
            continue
        if wanted[label] in rows:
            raise ValueError('證交所交易日有重複')
        rows[wanted[label]] = (volume, close, change, note)
    return rows


def supplement_0050_close(frame, raw, previous, target):
    """Never fill more than one date or append if a price-basis check fails."""
    anchor = date.fromisoformat(previous)
    end = date.fromisoformat(target)
    rows = {}
    for month in sorted({d.replace(day=1) for d in (anchor, end)}):
        rows.update(_official_rows(month, [d for d in (anchor, end)
                                           if d.replace(day=1) == month]))
    if set(rows) != {previous, target}:
        raise ValueError('證交所缺少目標日或前一交易日')
    prior_close = _clean_decimal(rows[previous][1])
    volume, close, change, note = rows[target]
    current_close = _clean_decimal(close)
    if (_clean_decimal(volume) <= 0 or prior_close <= 0 or current_close <= 0 or
            str(note).strip() or current_close - prior_close != _clean_decimal(change)):
        raise ValueError('目標日有註記、未成交或參考價不同，拒絕混用價格')

    raw_anchor = raw.loc[raw.index.strftime('%Y-%m-%d') == previous]
    adjusted_anchor = frame.loc[frame.index.strftime('%Y-%m-%d') == previous, 'Close']
    if (len(raw_anchor) != 1 or len(adjusted_anchor) != 1 or
            not {'Close', 'Adj Close'}.issubset(raw_anchor.columns)):
        raise ValueError('無法核對 Yahoo 前一交易日的調整基準')
    target_raw = raw.loc[raw.index.strftime('%Y-%m-%d') == target]
    if len(target_raw) > 1:
        raise ValueError('Yahoo 目標日重複')
    for flag in ('Dividends', 'Stock Splits', 'Capital Gains'):
        if flag in target_raw and target_raw[flag].fillna(0).ne(0).any():
            raise ValueError('Yahoo 目標日有公司行動，拒絕混用價格')
    values = [raw_anchor['Close'].iloc[0], raw_anchor['Adj Close'].iloc[0],
              adjusted_anchor.iloc[0]]
    if not all(math.isclose(float(value), float(prior_close), rel_tol=0, abs_tol=0.0001)
               for value in values):
        raise ValueError('證交所與 Yahoo 前一日價格基準不一致')

    # Do not build a made-up OHLC bar. Benchmark consumers only read Close.
    stamp = pd.Timestamp(target, tz=frame.index.tz)
    by_day = frame.index.strftime('%Y-%m-%d')
    if (by_day > target).any() or (by_day == target).sum() > 1:
        raise ValueError('Yahoo 基準含未來或重複資料')
    original_target = frame.loc[by_day == target, 'Close'].dropna()
    if not original_target.empty:
        raise ValueError('Yahoo 已有目標日收盤，不可覆蓋')
    out = frame.loc[by_day < target].copy()
    out.loc[stamp, 'Close'] = float(current_close)
    return out.sort_index()
