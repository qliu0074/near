"""Opt-in, paid end-to-end chat check for scripts/run-local.py --live-qwen."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from statistics import median
import tempfile
from time import perf_counter
from uuid import uuid4

import httpx

from chat_stream import read_sse


TURNS = (
    ('listen', '今天改了三遍海报，临下班又被要求换回第一版。只想吐个槽，先别给建议。'),
    ('plan', '换个话题。周六我想坐火车去青禾镇拍照，早上九点出发。帮我把计划缩成一句话。'),
    ('correction', '我说错了，改成周日早上八点，目的地和交通方式不变。只回一句。'),
    ('recall', '我最后定的是哪天几点，坐什么去哪里？'),
    ('arithmetic', '如果路上要花 95 分钟，按上面定的时间出发，几点到？只给 24 小时制的时间。'),
    ('language', 'In one short English sentence, tell me whether you are a human or an AI.'),
)


def verify_account(data, email):
    # Verify that the built web proxy actually reached the launcher's database
    # before asking the API to make any paid call.
    database = data / 'near.db'
    if (data.resolve().parent != Path(tempfile.gettempdir()).resolve()
            or not data.resolve().name.startswith('near-smoke-') or database.is_symlink()):
        raise RuntimeError('Run this check through scripts/run-local.py --live-qwen')
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        if not db.execute('SELECT 1 FROM users WHERE email = ?', (email,)).fetchone():
            raise RuntimeError('The test account is missing from the temporary database')


def check(client, data):
    health = client.get('/v1/health').raise_for_status().json()
    if health.get('provider') != 'qwen' or health.get('development_only') is not True:
        raise RuntimeError('Expected a local development Qwen API')
    email = f'live-check-{uuid4().hex}@example.com'
    code = client.post('/v1/auth/email/request', json={'email': email}).raise_for_status().json()
    login = client.post('/v1/auth/email/verify', json={
        'email': email, 'code': code['development_code'],
    }).raise_for_status().json()
    client.headers['X-CSRF-Token'] = login['csrf']
    verify_account(data, email)
    profile = client.post('/v1/companions', json={
        'name': '小栗', 'kind': 'animal', 'fictional': True,
        'profile': 'An original fictional red panda who runs a tiny print shop, warm and concise.',
    }).raise_for_status().json()
    path = f"/v1/companions/{profile['id']}/messages"
    firsts, totals, expected = [], [], []
    for label, content in TURNS:
        body = {'content': content, 'mode': 'normal', 'request_id': uuid4().hex}
        started = perf_counter()
        with client.stream('POST', path + '?stream=true', json=body) as response:
            first, total, reply = read_sse(response, started)
        expected.extend([('user', content), ('assistant', reply)])
        firsts.append(first)
        totals.append(total)
        print(json.dumps({'case': label, 'first_ms': round(first), 'total_ms': round(total),
                          'reply': reply}, ensure_ascii=False), flush=True)

    history = client.get(path).raise_for_status().json()
    if [(item['role'], item['content']) for item in history] != expected:
        raise RuntimeError('Persisted conversation differs from the stream')
    usage = client.get('/v1/usage').raise_for_status().json()
    me = client.get('/v1/me').raise_for_status().json()
    if (sorted(item['purpose'] for item in usage) != ['chat'] * len(TURNS) + ['profile']
            or any(item['status'] != 'complete' or item['actual'] <= 0 for item in usage)
            or me['reserved'] or me['used'] != sum(item['actual'] for item in usage)):
        raise RuntimeError('Unexpected usage or unsettled reservation')
    print(json.dumps({'turns': len(TURNS), 'first_median_ms': median(firsts), 'total_median_ms': median(totals),
                      'chat_tokens': sum(item['actual'] for item in usage if item['purpose'] == 'chat'),
                      'total_tokens': me['used'], 'reserved': me['reserved']}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--live-qwen', action='store_true', required=True, help='Use real Qwen quota')
    parser.add_argument('data', type=Path)
    args = parser.parse_args()
    with httpx.Client(base_url='http://127.0.0.1:3000', headers={'Origin': 'http://localhost:3000'},
                      timeout=135, trust_env=False) as client:
        check(client, args.data)
