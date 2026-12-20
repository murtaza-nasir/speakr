"""System Statistics overview for the admin dashboard.

One read for the whole tab: headline numbers for a range of days with the
range before it for comparison, recordings per day by source, processing
time and failure rate, model usage per day by operation, cost per model,
twelve months of cost and one row per user. The failed jobs are listed on
the Jobs tab (src/services/admin_jobs.py), by id and without titles.

Days are UTC calendar days, like the usage tables they read.
"""

import os
from collections import defaultdict
from datetime import date, datetime, timedelta
from statistics import median

from sqlalchemy import case, extract, literal_column
from sqlalchemy.orm import load_only

from src.database import db
from src.models import Recording, TokenUsage, TranscriptionUsage, User
from src.services import budget
from src.services.token_tracking import token_tracker

RANGES = (7, 30, 90)
SOURCES = ('upload', 'recording', 'merge', 'other')
_SOURCE_MAP = {'upload': 'upload', 'auto_process': 'upload', 'recording': 'recording',
               'recording_session': 'recording', 'merge': 'merge'}
# The columns the overview reads. The two budget columns are loaded for
# budget.usage_summaries; this module does not read them itself.
_USER_COLUMNS = ('id', 'username', 'storage_quota_mb', 'monthly_token_budget', 'monthly_transcription_budget')


def _source(value):
    return _SOURCE_MAP.get(value or 'upload', 'other')


def _days(start, end):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def _iso_day(value):
    """A calendar day from a SQL date or text result, as YYYY-MM-DD."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10]


def _day_expression(column):
    """The UTC calendar day of a datetime column as YYYY-MM-DD text.

    SQLite's date() returns text and PostgreSQL's to_char returns text.
    None on a dialect with neither, where the caller falls back to reading
    the recording rows and bucketing in Python.
    """
    dialect = db.engine.dialect.name
    if dialect == 'sqlite':
        return db.func.date(column)
    if dialect == 'postgresql':
        return db.func.to_char(column, literal_column("'YYYY-MM-DD'"))
    return None


def _empty_window():
    return {'llm_cost': 0.0, 'embedding_cost': 0.0, 'ai_requests': 0, 'cache_reads': 0, 'cache_writes': 0,
            'transcription_seconds': 0, 'transcription_cost': 0.0}


def _usage_windows(start, today, prev_start):
    """Tokens, cost and transcription seconds for the range and the one before it.

    The two ranges are adjacent (prev_start..start-1 and start..today), so
    both are read with one grouped token query and one transcription query,
    splitting the sums on TokenUsage.date >= start.
    """
    cur, prev = _empty_window(), _empty_window()

    def sum_when(condition, column):
        return db.func.sum(case((condition, column), else_=0))

    tok_cur = TokenUsage.date >= start
    tok_prev = TokenUsage.date < start
    tok = db.session.query(
        TokenUsage.operation_type,
        sum_when(tok_cur, TokenUsage.cost),
        sum_when(tok_cur, TokenUsage.request_count),
        sum_when(tok_cur, TokenUsage.cached_tokens),
        sum_when(tok_cur, TokenUsage.cache_write_tokens),
        sum_when(tok_prev, TokenUsage.cost),
        sum_when(tok_prev, TokenUsage.request_count),
        sum_when(tok_prev, TokenUsage.cached_tokens),
        sum_when(tok_prev, TokenUsage.cache_write_tokens),
    ).filter(TokenUsage.date >= prev_start, TokenUsage.date <= today) \
     .group_by(TokenUsage.operation_type).all()
    for op, c_cost, c_requests, c_cached, c_written, p_cost, p_requests, p_cached, p_written in tok:
        embedding = token_tracker.is_embedding_op(op)
        for out, cost, requests, cached, written in (
                (cur, c_cost, c_requests, c_cached, c_written),
                (prev, p_cost, p_requests, p_cached, p_written)):
            out['cache_reads'] += int(cached or 0)
            out['cache_writes'] += int(written or 0)
            if embedding:
                out['embedding_cost'] += float(cost or 0)
            else:
                out['llm_cost'] += float(cost or 0)
                out['ai_requests'] += int(requests or 0)

    tr_cur = TranscriptionUsage.date >= start
    tr_prev = TranscriptionUsage.date < start
    tr = db.session.query(
        sum_when(tr_cur, TranscriptionUsage.audio_duration_seconds),
        sum_when(tr_cur, TranscriptionUsage.estimated_cost),
        sum_when(tr_prev, TranscriptionUsage.audio_duration_seconds),
        sum_when(tr_prev, TranscriptionUsage.estimated_cost),
    ).filter(TranscriptionUsage.date >= prev_start, TranscriptionUsage.date <= today).first()
    for out, seconds, cost in ((cur, tr[0], tr[1]), (prev, tr[2], tr[3])):
        out['transcription_seconds'] = int(seconds or 0)
        out['transcription_cost'] = float(cost or 0)

    for out in (cur, prev):
        out['cost'] = round(out['llm_cost'] + out['embedding_cost'] + out['transcription_cost'], 6)
    return cur, prev


def _recordings_windows(start, today, prev_start):
    """Recordings created in the range and the one before it: count and active users."""
    lo = datetime.combine(start, datetime.min.time())
    hi = datetime.combine(today + timedelta(days=1), datetime.min.time())
    prev_lo = datetime.combine(prev_start, datetime.min.time())
    row = db.session.query(
        db.func.count(case((Recording.created_at >= lo, Recording.id))),
        db.func.count(db.func.distinct(case((Recording.created_at >= lo, Recording.user_id)))),
        db.func.count(case((Recording.created_at < lo, Recording.id))),
        db.func.count(db.func.distinct(case((Recording.created_at < lo, Recording.user_id)))),
    ).filter(Recording.created_at >= prev_lo, Recording.created_at < hi).first()
    return (int(row[0] or 0), int(row[1] or 0)), (int(row[2] or 0), int(row[3] or 0))


def _monthly_cost(months, today):
    y, m = today.year, today.month
    keys = []
    for _ in range(months):
        keys.append((y, m))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    keys.reverse()
    start = date(*keys[0], 1)
    rows = {k: {'year': k[0], 'month': k[1], 'llm_cost': 0.0, 'embedding_cost': 0.0,
                'transcription_cost': 0.0, 'llm_tokens': 0, 'embedding_tokens': 0, 'minutes': 0}
            for k in keys}
    y_, m_ = extract('year', TokenUsage.date), extract('month', TokenUsage.date)
    for yy, mm, op, tokens, cost in db.session.query(
            y_, m_, TokenUsage.operation_type, db.func.sum(TokenUsage.total_tokens), db.func.sum(TokenUsage.cost)) \
            .filter(TokenUsage.date >= start).group_by(y_, m_, TokenUsage.operation_type):
        row = rows.get((int(yy), int(mm)))
        if row is None:
            continue
        kind = 'embedding' if token_tracker.is_embedding_op(op) else 'llm'
        row[f'{kind}_cost'] += float(cost or 0)
        row[f'{kind}_tokens'] += int(tokens or 0)
    ty, tm = extract('year', TranscriptionUsage.date), extract('month', TranscriptionUsage.date)
    for yy, mm, seconds, cost in db.session.query(
            ty, tm, db.func.sum(TranscriptionUsage.audio_duration_seconds), db.func.sum(TranscriptionUsage.estimated_cost)) \
            .filter(TranscriptionUsage.date >= start).group_by(ty, tm):
        row = rows.get((int(yy), int(mm)))
        if row is not None:
            row['transcription_cost'] += float(cost or 0)
            row['minutes'] += int(seconds or 0) // 60
    return [rows[k] for k in keys]


def build_overview(days=30, today=None):
    days = days if days in RANGES else 30
    today = today or date.today()
    start = today - timedelta(days=days - 1)
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)
    lo = datetime.combine(start, datetime.min.time())
    hi = datetime.combine(today + timedelta(days=1), datetime.min.time())

    # ---- headline numbers, this range against the one before it
    cur, prev = _usage_windows(start, today, prev_start)
    (rec_cur, users_cur), (rec_prev, users_prev) = _recordings_windows(start, today, prev_start)
    storage = db.session.query(db.func.coalesce(db.func.sum(Recording.file_size), 0)) \
        .filter(Recording.audio_deleted_at.is_(None)).scalar() or 0

    # ---- recordings per day by source, processing time, failure rate
    daily_rec = {d.isoformat(): {'date': d.isoformat(), **{s: 0 for s in SOURCES}, 'failed': 0}
                 for d in _days(start, today)}
    failed = 0
    duration_count = 0
    day_expr = _day_expression(Recording.created_at)
    range_filter = (Recording.created_at >= lo, Recording.created_at < hi)
    if day_expr is not None:
        failed_case = case((Recording.status == 'FAILED', 1), else_=0)
        timed = ((Recording.status == 'COMPLETED')
                 & Recording.processing_time_seconds.isnot(None)
                 & (Recording.processing_time_seconds != 0))
        timed_case = case((timed, 1), else_=0)
        rows = db.session.query(
            day_expr, Recording.processing_source, db.func.count(Recording.id),
            db.func.sum(failed_case), db.func.sum(timed_case)) \
            .filter(*range_filter).group_by(day_expr, Recording.processing_source).all()
        for day_value, source, count, failed_count, timed_count in rows:
            day = daily_rec.get(_iso_day(day_value))
            if day is None:
                continue
            day[_source(source)] += int(count or 0)
            day['failed'] += int(failed_count or 0)
            failed += int(failed_count or 0)
            duration_count += int(timed_count or 0)
    else:
        # Dialects without a date expression keep the row scan, with only
        # the four columns the buckets and median need.
        rows = db.session.query(
            Recording.created_at, Recording.processing_source,
            Recording.status, Recording.processing_time_seconds) \
            .filter(*range_filter).all()
        for created, source, status, seconds in rows:
            day = daily_rec.get(created.date().isoformat())
            if day is None:
                continue
            day[_source(source)] += 1
            if status == 'FAILED':
                day['failed'] += 1
                failed += 1
            if status == 'COMPLETED' and seconds:
                duration_count += 1

    # Exact median from the one or two middle values, read with LIMIT/OFFSET
    # on both SQLite and PostgreSQL. statistics.median keeps the same rule
    # (avg of the two middle values for an even count) and int() the same
    # truncation as before.
    median_seconds = None
    if duration_count:
        lower = (duration_count - 1) // 2
        upper = duration_count // 2
        middle = [value for value, in db.session.query(Recording.processing_time_seconds)
                  .filter(*range_filter, Recording.status == 'COMPLETED',
                          Recording.processing_time_seconds.isnot(None),
                          Recording.processing_time_seconds != 0)
                  .order_by(Recording.processing_time_seconds)
                  .offset(lower).limit(upper - lower + 1)]
        if middle:
            median_seconds = int(median(middle))

    # ---- model usage per day by operation, transcription minutes per day
    # Embedding tokens run an order of magnitude above the rest, so they are
    # a series of their own; 'operations' holds the language-model calls.
    daily_use = {d.isoformat(): {'date': d.isoformat(), 'operations': {}, 'embedding_tokens': 0, 'minutes': 0}
                 for d in _days(start, today)}
    operations = defaultdict(int)
    for d, op, tokens in db.session.query(TokenUsage.date, TokenUsage.operation_type, db.func.sum(TokenUsage.total_tokens)) \
            .filter(TokenUsage.date >= start, TokenUsage.date <= today) \
            .group_by(TokenUsage.date, TokenUsage.operation_type):
        row = daily_use.get(d.isoformat())
        if row is None:
            continue
        if token_tracker.is_embedding_op(op):
            row['embedding_tokens'] += int(tokens or 0)
        else:
            row['operations'][op] = row['operations'].get(op, 0) + int(tokens or 0)
            operations[op] += int(tokens or 0)
    for d, seconds in db.session.query(TranscriptionUsage.date, db.func.sum(TranscriptionUsage.audio_duration_seconds)) \
            .filter(TranscriptionUsage.date >= start, TranscriptionUsage.date <= today).group_by(TranscriptionUsage.date):
        row = daily_use.get(d.isoformat())
        if row is not None:
            row['minutes'] += round((seconds or 0) / 60, 1)

    # ---- cost per model in the range
    by_model = []
    for model, op, tokens, requests, cost in db.session.query(
            TokenUsage.model_name, TokenUsage.operation_type, db.func.sum(TokenUsage.total_tokens),
            db.func.sum(TokenUsage.request_count), db.func.sum(TokenUsage.cost)) \
            .filter(TokenUsage.date >= start, TokenUsage.date <= today) \
            .group_by(TokenUsage.model_name, TokenUsage.operation_type):
        by_model.append(('embedding' if token_tracker.is_embedding_op(op) else 'llm', model or '', op,
                         int(tokens or 0), int(requests or 0), float(cost or 0)))
    models = {}
    for kind, model, _op, tokens, requests, cost in by_model:
        row = models.setdefault((kind, model), {'kind': kind, 'model': model, 'tokens': 0, 'minutes': 0,
                                                'requests': 0, 'cost': 0.0})
        row['tokens'] += tokens
        row['requests'] += requests
        row['cost'] += cost
    for model, connector, seconds, requests, cost in db.session.query(
            TranscriptionUsage.model_name, TranscriptionUsage.connector_type,
            db.func.sum(TranscriptionUsage.audio_duration_seconds), db.func.sum(TranscriptionUsage.request_count),
            db.func.sum(TranscriptionUsage.estimated_cost)) \
            .filter(TranscriptionUsage.date >= start, TranscriptionUsage.date <= today) \
            .group_by(TranscriptionUsage.model_name, TranscriptionUsage.connector_type):
        name = model or connector or ''
        row = models.setdefault(('transcription', name), {'kind': 'transcription', 'model': name, 'tokens': 0,
                                                          'minutes': 0, 'requests': 0, 'cost': 0.0})
        row['minutes'] += round((seconds or 0) / 60, 1)
        row['requests'] += int(requests or 0)
        row['cost'] += float(cost or 0)
    model_rows = sorted(models.values(), key=lambda r: (-r['cost'], -r['tokens'], -r['minutes'], r['model']))

    # ---- one row per user
    rec_agg = db.session.query(
        Recording.user_id.label('user_id'),
        db.func.count(Recording.id).label('recording_count'),
        db.func.coalesce(db.func.sum(case((Recording.audio_deleted_at.is_(None), Recording.file_size), else_=0)), 0) \
            .label('recording_storage'),
        db.func.max(Recording.created_at).label('last_recording_at'),
    ).group_by(Recording.user_id).subquery()
    user_rows = db.session.query(
        User, rec_agg.c.recording_count, rec_agg.c.recording_storage, rec_agg.c.last_recording_at) \
        .outerjoin(rec_agg, rec_agg.c.user_id == User.id) \
        .options(load_only(*[getattr(User, name) for name in _USER_COLUMNS])) \
        .order_by(User.username).all()
    all_users = [row[0] for row in user_rows]
    summaries = budget.usage_summaries(all_users, today)
    users = []
    for u, rec_n, rec_size, last in user_rows:
        n, size = int(rec_n or 0), int(rec_size or 0)
        tok, tra = summaries[u.id]['tokens'], summaries[u.id]['transcription']
        users.append({
            'id': u.id, 'username': u.username, 'recordings': n, 'storage': size,
            'storage_quota': u.storage_quota_mb * 1024 * 1024 if u.storage_quota_mb else None,
            'storage_pct': round(size / (u.storage_quota_mb * 1024 * 1024) * 100, 1) if u.storage_quota_mb else None,
            'storage_level': budget.meter_level(size, u.storage_quota_mb * 1024 * 1024 if u.storage_quota_mb else None),
            'last_recording_at': last.isoformat() + 'Z' if last else None,
            'tokens_month': tok['used'], 'token_budget': tok['limit'], 'token_pct': tok['percentage'],
            'minutes_month': tra['used_minutes'], 'minutes_budget': tra['limit_minutes'],
            'minutes_pct': tra['percentage'],
            'token_level': tok['level'], 'minutes_level': tra['level'],
            'cost_month': round(tok['cost'] + tra['cost'], 6),
        })

    from src.services.embeddings import embeddings_are_local
    return {
        'days': days,
        'start': start.isoformat(),
        'end': today.isoformat(),
        'overview': {
            'recordings': {'current': rec_cur, 'previous': rec_prev},
            'audio_minutes': {'current': cur['transcription_seconds'] // 60, 'previous': prev['transcription_seconds'] // 60},
            'ai_cost': {'current': cur['cost'], 'previous': prev['cost']},
            'ai_requests': {'current': cur['ai_requests'], 'previous': prev['ai_requests']},
            'active_users': {'current': users_cur, 'previous': users_prev, 'total': len(users)},
            'storage': int(storage),
        },
        'activity': {
            'daily': list(daily_rec.values()),
            'created': rec_cur,
            'failed': failed,
            'failure_rate': round(failed / rec_cur * 100, 1) if rec_cur else None,
            'median_processing_seconds': median_seconds,
        },
        'usage': {
            'daily': list(daily_use.values()),
            'operations': [op for op, _ in sorted(operations.items(), key=lambda kv: -kv[1])],
            'by_model': model_rows,
            # Prompt tokens served from a prefix cache, as the backend reports them.
            'cache_reads': cur['cache_reads'],
            'cache_writes': cur['cache_writes'],
            'monthly': _monthly_cost(12, today),
            'embeddings_local': embeddings_are_local(),
            'models_local': os.environ.get('MODELS_ARE_LOCAL', 'false').lower() == 'true',
        },
        'users': users,
    }
