"""Local recall, ordered history and admission before chargeable work."""
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from app.models import Call, Companion, Memory, Message, Operation, Outbox, User
from app.providers import Reply, estimate_input
from app.search import Search
from app.worker import purge_expired
from test_api import client, companion, login, send


@pytest.mark.parametrize('stream,query,excerpt', [
    (True, '我想了解小提琴的事情', '周三学习小提琴'),
    (False, '猫', '小花是一只猫'),
    (False, 'How about LAVENDER?', 'I like lavender tea.'),
    (True, 'Ｃａｆé', 'Café Sundays'),
])
def test_local_memory_survives_expiry_and_obeys_consent(client, stream, query, excerpt):
    login(client)
    cid = companion(client)
    db_factory = client.app.state.db
    assert client.get('/v1/me').json()['memory_search'] == 'local'
    assert send(client, cid, content=excerpt).is_success
    path = f'/v1/companions/{cid}'
    source = client.get(path + '/messages').json()[0]['id']
    body = {'source_message_id': source, 'consent': True}
    saved = client.post(path + '/memories', json=body).json()['id']
    assert client.post(path + '/memories', json=body).json()['id'] == saved
    with db_factory.begin() as db:
        assert len(db.scalars(select(Outbox)).all()) == 1
        db.execute(update(Message).values(expires=time.time() - 10))
        owner = db.scalar(select(User.id))
        for key, user, character, deleted in [('deleted', owner, cid, True),
                ('other-companion', owner, 'other', False), ('other-user', 'other', cid, False)]:
            db.add(Memory(owner=user, companion=character, deleted=deleted, source=key,
                          content=excerpt + ' SECRET'))
        db.add(Memory(owner=owner, companion=cid, source='different', content='Unrelated'))
    purge_expired(db_factory)
    assert client.get(path + '/messages').json() == []
    prompts = []

    def capture(messages):
        prompts.append(messages)
        return Reply('ok', 3)

    client.app.state.provider.complete = capture
    for index, mode in enumerate(['normal', 'fast', 'normal']):
        if index == 2:
            assert client.delete('/v1/memories/' + saved).is_success
        response = client.post(path + f'/messages?stream={str(stream).lower()}',
            json={'content': query, 'request_id': f'local-memory-{index}', 'mode': mode})
        assert response.is_success
        if stream:
            assert '"type": "done"' in response.text
    assert f'MEMORY DATA: ["{excerpt}"]' in prompts[0][0]['content']
    assert all('MEMORY DATA: []' in prompt[0]['content'] for prompt in prompts[1:])
    with db_factory() as db:
        assert not db.scalars(select(Operation)).all()


def test_local_recall_excludes_sources_already_in_recent_history(client):
    login(client)
    cid = companion(client)
    assert send(client, cid, content='Lavender tea from my garden').is_success
    path = f'/v1/companions/{cid}'
    source = client.get(path + '/messages').json()[0]['id']
    assert client.post(path + '/memories', json={'source_message_id': source, 'consent': True}).is_success
    captured = []
    def capture(messages):
        captured.extend(messages)
        return Reply('ok', 3)
    client.app.state.provider.complete = capture
    assert send(client, cid, key='next-turn', content='Lavender?').is_success
    assert 'MEMORY DATA: []' in captured[0]['content']
    assert captured[1]['content'] == 'Lavender tea from my garden'


def test_trim_oldest_history_and_keep_latest_input(client):
    login(client)
    cid = companion(client)
    with client.app.state.db.begin() as db:
        owner = db.scalar(select(User.id))
        for i in range(12):
            db.add(Message(owner=owner, companion=cid, role='assistant' if i % 2 else 'user',
                           created=time.time() - 20 + i, content=f'turn-{i} ' + '汉' * 590))
    prompt = []
    def capture(messages):
        prompt.extend(messages)
        return Reply('ok', 3)
    client.app.state.provider.complete = capture
    content = '问' * 2000
    assert send(client, cid, content=content).is_success
    assert prompt[-1]['content'] == content
    assert prompt[-2]['content'].startswith('turn-11 ')
    assert prompt[1]['role'] == 'user' and 'turn-0 ' not in str(prompt)
    assert estimate_input(prompt) + client.app.state.settings.max_output <= 24000
    assert len(client.get(f'/v1/companions/{cid}/messages').json()) == 14


def test_coarse_clock_keeps_turn_order(client, monkeypatch):
    login(client)
    cid = companion(client)
    now = time.time()
    monkeypatch.setattr('app.main.time', SimpleNamespace(time=lambda: now))
    assert send(client, cid).is_success
    assert send(client, cid, key='second-key').is_success
    messages = client.get(f'/v1/companions/{cid}/messages').json()
    assert [m['role'] for m in messages] == ['user', 'assistant'] * 2
    assert all(a['created'] < b['created'] for a, b in zip(messages, messages[1:]))


def test_no_paid_retrieval_without_memories_or_when_rate_limited(client, monkeypatch):
    login(client)
    cid = companion(client)
    object.__setattr__(client.app.state.settings, 'es_url', 'http://search.invalid')
    def unexpected(*args):
        pytest.fail('No embedding or search should be started')
    monkeypatch.setattr('app.main.query_embedding', unexpected)
    monkeypatch.setattr(Search, 'retrieve', unexpected)
    assert send(client, cid).is_success
    with client.app.state.db.begin() as db:
        owner = db.scalar(select(User.id))
        db.add(Memory(owner=owner, companion=cid, content='tea', source='saved'))
        db.add_all(Call(owner=owner, companion=cid, key=f'history-{i}', fingerprint='hash',
                        status='complete', reserved=10) for i in range(9))
    assert send(client, cid).json()['replayed']
    assert send(client, cid, key='eleventh-key').status_code == 429
    assert client.get('/v1/me').json()['reserved'] == 0


def test_no_paid_profile_when_companion_limit_reached(client, monkeypatch):
    login(client)
    with client.app.state.db.begin() as db:
        owner = db.scalar(select(User.id))
        db.add_all(Companion(owner=owner, name=f'Name {i}', kind='animal', profile='fox') for i in range(20))
    object.__setattr__(client.app.state.settings, 'provider', 'qwen')
    monkeypatch.setattr('app.lifecycle.generate_profile', lambda *args: pytest.fail('No profile charge'))
    response = client.post('/v1/companions', json={
        'name': 'Name', 'kind': 'animal', 'profile': 'fox', 'fictional': True})
    assert response.status_code == 409
