"""Measure concurrent mock chat streams through the local built web proxy."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import sqlite3
from statistics import median
import tempfile
from threading import Barrier
from time import perf_counter, time
from uuid import uuid4

import httpx

from chat_stream import read_sse


ORIGIN = 'http://localhost:3000'


def temporary_database(data: Path) -> Path:
    database = data / 'near.db'
    expected = {
        'APP_ENV': 'development', 'AI_PROVIDER': 'mock', 'EMAIL_MODE': 'development',
        'NEAR_SKIP_DOTENV': '1', 'ELASTICSEARCH_URL': '', 'WEB_ORIGIN': ORIGIN,
        'DATABASE_URL': 'sqlite:///' + database.as_posix(),
    }
    if (any(os.getenv(k) != v for k, v in expected.items())
            or data.resolve().parent != Path(tempfile.gettempdir()).resolve()
            or not data.resolve().name.startswith('near-smoke-')
            or not database.is_file() or database.is_symlink()):
        raise ValueError('Use scripts/run-local.py --load-test with a fresh mock database.')
    return database


def seed_users(database, count):
    # Seed separate sessions outside the timed section. Email login is rate
    # limited per IP, and each level needs its own users for the chat quota.
    users = []
    with closing(sqlite3.connect(database)) as db, db:
        if db.execute('SELECT 1 FROM users LIMIT 1').fetchone():
            raise ValueError('Refusing to seed an existing user database.')
        for _ in range(count):
            owner, companion = str(uuid4()), str(uuid4())
            token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            db.execute('INSERT INTO users (id, email, used, reserved) VALUES (?, ?, 0, 0)',
                       (owner, f'{owner}@example.com'))
            db.execute('INSERT INTO sessions (digest, owner, csrf, expires) VALUES (?, ?, ?, ?)',
                       (hashlib.sha256(token.encode()).hexdigest(), owner, csrf, time() + 3600))
            db.execute('INSERT INTO companions (id, owner, name, kind, profile, portrait_count, version) '
                       'VALUES (?, ?, ?, ?, ?, 0, 1)', (companion, owner, 'Fox', 'animal', 'A fictional fox.'))
            users.append((companion, {'Cookie': f'near_session={token}', 'X-CSRF-Token': csrf}))
    return users


@dataclass
class Result:
    status: str
    error: str = ''
    first_ms: float | None = None
    total_ms: float | None = None


def chat(client, user, gate):
    companion, headers = user
    path = f'/v1/companions/{companion}/messages?stream=true'
    body = {'request_id': uuid4().hex, 'content': 'Tell me about a walk in the park.'}
    status = 'no_response'
    gate.wait()
    started = perf_counter()
    try:
        with client.stream('POST', path, headers=headers, json=body) as response:
            status = str(response.status_code)
            first, total, _ = read_sse(response, started)
            return Result(status, first_ms=first, total_ms=total)
    except httpx.HTTPError as error:
        return Result(status, type(error).__name__)
    except ValueError as error:
        return Result(status, str(error))


def latency(values):
    if not values:
        return None
    # Nearest-rank p95 never extrapolates beyond the slowest observed reply.
    p95 = sorted(values)[math.ceil(0.95 * len(values)) - 1]
    return {'median': round(median(values), 2), 'p95': round(p95, 2)}


def run_level(client, users, rounds):
    results = []
    elapsed = 0
    with ThreadPoolExecutor(max_workers=len(users)) as pool:
        for _ in range(rounds):
            gate = Barrier(len(users) + 1, timeout=30)
            jobs = [pool.submit(chat, client, user, gate) for user in users]
            started = perf_counter()
            gate.wait()
            results.extend(job.result() for job in jobs)
            elapsed += perf_counter() - started
    good = [result for result in results if not result.error]
    return {
        'concurrency': len(users), 'rounds': rounds, 'requests': len(results),
        'success': len(good), 'failed': len(results) - len(good),
        'status': Counter(r.status for r in results),
        'errors': Counter(r.error for r in results if r.error),
        'elapsed_s': round(elapsed, 4), 'success_rps': round(len(good) / elapsed, 2),
        'first_delta_ms': latency([r.first_ms for r in good]),
        'total_ms': latency([r.total_ms for r in good]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('data', type=Path)
    parser.add_argument('--levels', default='1,4,8,16,32')
    parser.add_argument('--rounds', type=int, default=3)
    args = parser.parse_args()
    try:
        levels = [int(level) for level in args.levels.split(',')]
        if not all(1 <= level <= 64 for level in levels):
            raise ValueError
    except ValueError:
        parser.error('--levels must be a comma-separated list of integers from 1 to 64')
    if not 1 <= args.rounds <= 10 or sum(levels) * args.rounds > 1500:
        parser.error('Use 1–10 rounds and at most 1500 chat requests.')
    database = temporary_database(args.data)
    failed = False
    limits = httpx.Limits(max_connections=max(levels), max_keepalive_connections=max(levels))
    with httpx.Client(base_url='http://127.0.0.1:3000', headers={'Origin': ORIGIN},
                      timeout=30, trust_env=False, limits=limits) as client:
        health = client.get('/v1/health').raise_for_status().json()
        if health.get('provider') != 'mock' or health.get('development_only') is not True:
            parser.error('The web proxy is not connected to a mock development API.')
        users = seed_users(database, sum(levels))
        # Verify the proxy routes to the database we just seeded.
        client.get('/v1/me', headers=users[0][1]).raise_for_status()
        for level in levels:
            group, users = users[:level], users[level:]
            report = run_level(client, group, args.rounds)
            print(json.dumps(report), flush=True)
            failed |= report['failed'] > 0
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
