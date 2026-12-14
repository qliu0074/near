import hashlib
import json
from pathlib import Path
import sys

import httpx
import pytest
from sqlalchemy import create_engine, select

from app.models import Base, Companion, Session, User


@pytest.fixture
def load(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'tests'))
    import chat_load
    return chat_load


@pytest.fixture
def isolated(load, tmp_path, monkeypatch):
    data = tmp_path / 'near-smoke-unit'
    data.mkdir()
    database = data / 'near.db'
    monkeypatch.setattr(load.tempfile, 'gettempdir', lambda: str(tmp_path))
    url = 'sqlite:///' + database.as_posix()
    for name, value in dict(APP_ENV='development', AI_PROVIDER='mock', EMAIL_MODE='development',
                            NEAR_SKIP_DOTENV='1', ELASTICSEARCH_URL='', DATABASE_URL=url,
                            WEB_ORIGIN=load.ORIGIN).items():
        monkeypatch.setenv(name, value)
    engine = create_engine(url)
    try:
        Base.metadata.create_all(engine)
        yield data, engine
    finally:
        engine.dispose()


def test_isolation_and_sessions(load, isolated, monkeypatch):
    data, engine = isolated
    for key, value in [('AI_PROVIDER', 'qwen'), ('DATABASE_URL', 'sqlite:///./near.db'),
                       ('APP_ENV', 'production'), ('NEAR_SKIP_DOTENV', '0')]:
        with monkeypatch.context() as patch:
            patch.setenv(key, value)
            with pytest.raises(ValueError, match='fresh mock'):
                load.temporary_database(data)
    database = load.temporary_database(data)
    users = load.seed_users(database, 2)
    with pytest.raises(ValueError, match='existing user'):
        load.seed_users(database, 1)
    with engine.connect() as db:
        assert len(db.execute(select(User.id)).all()) == 2
        for companion, headers in users:
            token = headers['Cookie'].removeprefix('near_session=')
            digest = hashlib.sha256(token.encode()).hexdigest()
            owner, csrf = db.execute(select(Session.owner, Session.csrf).where(Session.digest == digest)).one()
            assert csrf == headers['X-CSRF-Token']
            assert owner == db.scalar(select(Companion.owner).where(Companion.id == companion))


def stream(text):
    return httpx.Response(200, headers={'Content-Type': 'text/event-stream; charset=utf-8'},
                          request=httpx.Request('POST', 'http://localhost/'), text=text)


DELTA = 'data: {"type":"delta","text":"好"}\n\n'
DONE = 'data: {"type":"done","reply":"好","replayed":false}\n\n'


def test_first_text_and_complete_reply(load, monkeypatch):
    import chat_stream
    clock = iter([10.25, 10.75])
    monkeypatch.setattr(chat_stream, 'perf_counter', lambda: next(clock))
    response = stream(': heartbeat\n\ndata: {"type":"warning"}\n\ndata: {"type":"delta","text":""}\n\n'
                      + DELTA + DONE)
    assert load.read_sse(response, 10) == (250, 750, '好')


@pytest.mark.parametrize('text', [
    DELTA, DONE, DELTA + DONE.rstrip(), DELTA + DONE + DONE, DELTA + DONE + DELTA,
    DELTA + DONE.replace('false', 'true'), DELTA + DONE.replace('好', '错'),
    DELTA + 'data: {"type":"error"}\n\n' + DONE, 'data: broken\n\n',
])
def test_http_200_does_not_guarantee_success(load, text):
    with pytest.raises(ValueError):
        load.read_sse(stream(text), 0)


def test_whitespace_does_not_count_as_first_text(load, monkeypatch):
    import chat_stream
    space = DELTA.replace('好', ' ')
    with pytest.raises(ValueError):
        load.read_sse(stream(space + DONE.replace('好', ' ')), 0)
    clock = iter([10.1, 10.5])
    monkeypatch.setattr(chat_stream, 'perf_counter', lambda: next(clock))
    first, total, reply = load.read_sse(stream(space + DELTA + DONE.replace('好', ' 好')), 10)
    assert first == pytest.approx(100) and total == 500 and reply == ' 好'


def test_live_account_must_be_in_temporary_database(load, isolated, tmp_path):
    import qwen_chat
    data, engine = isolated
    with pytest.raises(RuntimeError, match='missing'):
        qwen_chat.verify_account(data, 'temporary@example.com')
    with engine.begin() as db:
        db.execute(User.__table__.insert().values(email='temporary@example.com'))
    qwen_chat.verify_account(data, 'temporary@example.com')
    with pytest.raises(RuntimeError, match='run-local'):
        qwen_chat.verify_account(tmp_path, 'temporary@example.com')


def test_mixed_results_and_percentiles(load):
    def mock(request):
        if '/good/' in request.url.path:
            return stream(DELTA + DONE)
        if '/busy/' in request.url.path:
            return httpx.Response(503)
        return stream(DELTA)

    with httpx.Client(base_url=load.ORIGIN, transport=httpx.MockTransport(mock)) as client:
        report = load.run_level(client, [('good', {}), ('busy', {}), ('cut', {})], 2)
    assert (report['requests'], report['success'], report['failed']) == (6, 2, 4)
    assert report['status'] == {'200': 4, '503': 2}
    assert report['errors'] == {'HTTPStatusError': 2, 'incomplete_stream': 2}
    assert report['total_ms']['p95'] >= report['first_delta_ms']['p95']
    assert load.latency([]) is None
    assert load.latency(list(range(1, 21))) == {'median': 10.5, 'p95': 19}


def test_non_mock_server_refused_before_seeding(load, isolated, monkeypatch):
    data, engine = isolated
    monkeypatch.setattr(sys, 'argv', ['chat_load.py', str(data)])
    monkeypatch.setattr(httpx.Client, 'get', lambda self, path: httpx.Response(
        200, request=httpx.Request('GET', load.ORIGIN + path),
        json={'provider': 'qwen', 'development_only': True}))
    with pytest.raises(SystemExit) as error:
        load.main()
    assert error.value.code == 2
    with engine.connect() as db:
        assert db.scalar(select(User.id)) is None


def test_cli_reports_every_level_and_exits_nonzero_on_failure(load, isolated, monkeypatch, capsys):
    data, _ = isolated
    monkeypatch.setattr(sys, 'argv', ['chat_load.py', str(data), '--levels', '1,2', '--rounds', '2'])
    client = httpx.Client
    sessions = set()

    def mock(request):
        if request.url.path == '/v1/health':
            return httpx.Response(200, json={'provider': 'mock', 'development_only': True})
        if request.url.path == '/v1/me':
            return httpx.Response(200)
        assert request.method == 'POST' and request.url.params['stream'] == 'true'
        sessions.add(request.headers['Cookie'])
        return stream(DELTA if len(sessions) == 1 else DELTA + DONE)

    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: client(transport=httpx.MockTransport(mock), **kwargs))
    assert load.main() == 1
    reports = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(r['requests'], r['failed']) for r in reports] == [(2, 2), (4, 0)]
    assert reports[0]['total_ms'] is None
    assert len(sessions) == 3
