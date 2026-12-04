"""zee | Weekly-close verification rules exported from the reviewed workbench."""
from datetime import datetime, timezone, time as daytime
from decimal import Decimal
import re
from zoneinfo import ZoneInfo

CHINA = ZoneInfo('Asia/Shanghai')
PRICES = ('last', 'previous_close', 'open', 'high', 'low')
UNITS = {'price': 'CNY/share', 'volume': 'share', 'amount': 'CNY'}
ENDPOINTS = {'sina': 'https://hq.sinajs.cn/list=', 'tencent': 'https://qt.gtimg.cn/q='}
VOLUME_TOLERANCE = Decimal('100')
AMOUNT_TOLERANCE = Decimal('10000')


def _utc(value=None):
    result = datetime.now(timezone.utc) if value is None else datetime.fromisoformat(value) if isinstance(value, str) else value
    if result.tzinfo is None:
        raise ValueError('Quote timestamps must carry a timezone.')
    return result.astimezone(timezone.utc)


def _number(value, label, integer=False):
    """Require finite positive decimal text; no NaN, inf, blank, or zero filling."""
    if not isinstance(value, str) or not re.fullmatch(r'\d+(?:\.\d+)?', value):
        raise ValueError('Invalid quote numeric field: ' + label)
    result = Decimal(value)
    if result <= 0 or (integer and result != result.to_integral_value()):
        raise ValueError('Nonpositive or fractional count: ' + label)
    return result


def _symbol(item):
    if item['asset_type'] != 'stock' or item['exchange'] not in ('XSHG', 'XSHE'):
        raise ValueError('Only reviewed Shanghai/Shenzhen ordinary stocks are supported.')
    if item['id'] != item['symbol'] + '.' + item['exchange'] or not re.fullmatch(r'\d{6}', item['symbol']):
        raise ValueError('Quote instrument identity mismatch.')
    return ('sh' if item['exchange'] == 'XSHG' else 'sz') + item['symbol']


def parse_quotes(provider, raw, instruments, captured_at_utc):
    """Parse an entire provider batch or fail; never combine partial providers.

    Tencent integer lots/10000-CNY units are preserved as coarse measurements.
    Sina carries individual shares and CNY. We retain decimal text for exact
    cross-source comparisons and export finite numeric values for the R reader.
    """
    if provider not in ENDPOINTS or not 1 <= len(instruments) <= 7:
        raise ValueError('Unsupported provider or batch size.')
    wanted = {_symbol(item): item for item in instruments}
    if len(wanted) != len(instruments):
        raise ValueError('Duplicate requested instrument.')
    text = raw.decode('gb18030', errors='strict')
    expression = r'var\s+hq_str_((?:sh|sz)\d{6})="([^"\r\n]*)"\s*;' if provider == 'sina' else r'v_((?:sh|sz)\d{6})="([^"\r\n]*)"\s*;'
    matches = list(re.finditer(expression, text))
    if re.sub(expression, '', text).strip() or len(matches) != len(wanted):
        raise ValueError('Malformed, extra, or incomplete quote batch.')
    captured = _utc(captured_at_utc)
    seen, quotes = set(), []
    for match in matches:
        symbol, body = match.groups()
        if symbol not in wanted or symbol in seen:
            raise ValueError('Unexpected/duplicate quote identity.')
        seen.add(symbol)
        item = wanted[symbol]
        fields = body.split(',' if provider == 'sina' else '~')
        if len(fields) < (33 if provider == 'sina' else 49):
            raise ValueError('Quote field count changed.')
        if provider == 'sina':
            name = fields[0]
            values = dict(zip(PRICES, (fields[3], fields[2], fields[1], fields[4], fields[5])))
            volume, amount = _number(fields[8], 'volume', True), _number(fields[9], 'amount')
            quoted = datetime.strptime(fields[30] + ' ' + fields[31], '%Y-%m-%d %H:%M:%S').replace(tzinfo=CHINA)
            if fields[32] != '00':
                raise ValueError('Sina status is not the reviewed normal-trading status.')
        else:
            name = fields[1]
            if fields[2] != item['symbol'] or 'CNY' not in fields:
                raise ValueError('Tencent code or currency changed.')
            values = dict(zip(PRICES, (fields[3], fields[4], fields[5], fields[33], fields[34])))
            volume = _number(fields[6], 'volume', True) * 100
            if _number(fields[36], 'repeated volume', True) * 100 != volume:
                raise ValueError('Tencent duplicate volume fields disagree.')
            amount = _number(fields[37], 'amount', True) * 10000
            quoted = datetime.strptime(fields[30], '%Y%m%d%H%M%S').replace(tzinfo=CHINA)
        if name != item['name']:
            raise ValueError('Quote name does not match the reviewed security identity.')
        numbers = {key: _number(value, key) for key, value in values.items()}
        if quoted.astimezone(timezone.utc) > captured or not daytime(9, 25) <= quoted.time() <= daytime(18):
            raise ValueError('Future quote or unsupported source update time.')
        if not numbers['low'] <= min(numbers['open'], numbers['last']) <= max(numbers['open'], numbers['last']) <= numbers['high']:
            raise ValueError('OHLC quote order is invalid.')
        # A whole coarse quantum is the bound, not a claim of nearest rounding.
        vq = VOLUME_TOLERANCE if provider == 'tencent' else Decimal('0')
        aq = AMOUNT_TOLERANCE if provider == 'tencent' else Decimal('0.01')
        if amount + aq < numbers['low'] * max(Decimal(0), volume - vq) or amount - aq > numbers['high'] * (volume + vq):
            raise ValueError('Amount/volume implied price lies outside the quote range.')
        decimal_values = {**{key: str(value) for key, value in numbers.items()}, 'volume_shares': str(volume), 'amount_cny': str(amount)}
        quotes.append({
            'instrument_id': item['id'], 'name': name, 'exchange': item['exchange'],
            'provider': provider, 'price_adjustment': 'none', 'price_basis': 'raw_quote',
            'currency': 'CNY', 'units': UNITS.copy(),
            **{key: float(value) for key, value in numbers.items()},
            'volume_shares': int(volume), 'amount_cny': float(amount),
            'decimal_values': decimal_values,
            'quoted_at_utc': quoted.astimezone(timezone.utc).isoformat(),
            'quoted_at_local': quoted.isoformat(), 'trade_date': quoted.date().isoformat(),
            'timestamp_meaning': 'provider_quote_update_not_last_trade',
            'previous_close_basis': 'provider_previous_close_reference_not_total_return',
            'corporate_action_on_quote_date': None,
            'volume_precision_shares': int(vq) or 1,
            'amount_precision_cny': int(aq) if provider == 'tencent' else 0.01,
        })
    return sorted(quotes, key=lambda q: q['instrument_id'])


def _market_time(market, field):
    """Resolve shared market-session settings; no second runtime configuration."""
    if market['timezone'] != 'Asia/Shanghai':
        raise ValueError('Quote market timezone is not supported.')
    return datetime.strptime(market[field], '%H:%M').time()


def validate_session(quotes, calendars, captured_at_utc, market):
    """Require the latest observable exchange session, not today's fetch date."""
    local = _utc(captured_at_utc).astimezone(CHINA)
    for quote in quotes:
        calendar = calendars[quote['exchange']]
        if not calendar['official_overlap']['start'] <= local.date().isoformat() <= calendar['official_overlap']['end']:
            raise ValueError('Calendar coverage does not certify capture date.')
        cutoff = local.date().isoformat()
        eligible = [day for day in calendar['dates'] if day < cutoff or (day == cutoff and local.time() >= _market_time(market, 'session_open'))]
        if not eligible or quote['trade_date'] != max(eligible):
            raise ValueError('Quote is not from the latest observable verified session.')


def cross_check(sina, tencent, max_timestamp_skew_seconds):
    """Prices must agree exactly; quantity differences have documented quanta.

    Post-close comparison means matching session totals at different update
    times. It explicitly does not claim simultaneous observations. During a
    session, asynchronous moving prices are conservatively unverified.
    """
    left = {q['instrument_id']: q for q in sina}
    right = {q['instrument_id']: q for q in tencent}
    if not left or set(left) != set(right):
        raise ValueError('Cross-source instrument set mismatch.')
    results = []
    for instrument in sorted(left):
        a, b = left[instrument], right[instrument]
        if a['units'] != UNITS or b['units'] != UNITS or a['price_adjustment'] != 'none' or b['price_adjustment'] != 'none' or a['trade_date'] != b['trade_date']:
            raise ValueError('Cross-source date, unit, or adjustment mismatch.')
        sa, sb = _utc(a['quoted_at_utc']), _utc(b['quoted_at_utc'])
        closed = sa.astimezone(CHINA).time() >= daytime(15, 30) and sb.astimezone(CHINA).time() >= daytime(15, 30)
        gap = abs((sa - sb).total_seconds())
        if not closed and gap > max_timestamp_skew_seconds:
            raise ValueError('Intraday source timestamps are not comparable.')
        differences = {field: abs(Decimal(a['decimal_values'][field]) - Decimal(b['decimal_values'][field])) for field in (*PRICES, 'volume_shares', 'amount_cny')}
        if any(differences[field] != 0 for field in PRICES) or differences['volume_shares'] > VOLUME_TOLERANCE or differences['amount_cny'] > AMOUNT_TOLERANCE:
            raise ValueError('Cross-source quote values exceed field-specific bounds: ' + instrument + ' ' + str(differences))
        results.append({'instrument_id': instrument, 'comparison_mode': 'same_closed_session_not_simultaneous' if closed else 'nearby_updates_exact_prices',
                        'timestamp_gap_seconds': gap, 'differences': {k: str(v) for k, v in differences.items()},
                        'tolerances': {**{k: '0' for k in PRICES}, 'volume_shares': '100', 'amount_cny': '10000'}})
    return {'status': 'passed', 'count': len(results), 'details': results,
            'limitation': 'Two web feeds may share upstream data; comparison is not independent exchange certification.'}
