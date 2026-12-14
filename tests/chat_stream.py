"""Validate a fresh Near chat stream before counting it as a successful reply."""
import json
from time import perf_counter

import httpx


def read_sse(response: httpx.Response, started: float) -> tuple[float, float, str]:
    """Return milliseconds to first text and EOF, and the verified final text."""
    response.raise_for_status()
    media_type = response.headers.get('content-type', '').split(';')[0].strip().lower()
    if response.status_code != 200 or media_type != 'text/event-stream':
        raise ValueError('unexpected_response')
    first_ms = None
    parts = []
    reply = None
    data = []
    for line in response.iter_lines():
        if line.startswith('data:'):
            data.append(line[5:].lstrip(' '))
        if line or not data:
            continue
        try:
            event = json.loads('\n'.join(data))
        except json.JSONDecodeError:
            raise ValueError('invalid_json') from None
        data.clear()
        if not isinstance(event, dict) or reply is not None:
            raise ValueError('unexpected_event')
        kind = event.get('type')
        if kind == 'delta':
            text = event.get('text')
            if not isinstance(text, str):
                raise ValueError('invalid_delta')
            if text.strip() and first_ms is None:
                first_ms = (perf_counter() - started) * 1000
            parts.append(text)
        elif kind == 'done':
            if event.get('replayed') is not False:
                raise ValueError('unexpected_replay')
            reply = event.get('reply')
            if first_ms is None or reply != ''.join(parts):
                raise ValueError('reply_mismatch')
        elif kind == 'error':
            raise ValueError('stream_error')
        elif kind != 'warning':
            raise ValueError('unexpected_event')
    if data or reply is None:
        raise ValueError('incomplete_stream')
    return first_ms, (perf_counter() - started) * 1000, reply
