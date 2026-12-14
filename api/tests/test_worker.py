import json
import time
from dataclasses import replace
from unittest.mock import Mock

import pytest
from sqlalchemy import delete, event, select, update

from app import worker
from app.models import Event, Memory, Message, Operation, Outbox, SiteBudget, User
from test_api import client, companion, login, send


def save_memory(client):
    login(client)
    cid = companion(client)
    assert send(client, cid).status_code == 200
    messages = client.get(f'/v1/companions/{cid}/messages').json()
    mid = next(m['id'] for m in messages if m['role'] == 'user')
    return client.post(f'/v1/companions/{cid}/memories',
        json={'source_message_id': mid, 'consent': True}).json()['id']


def test_keyword_only_indexing_uses_no_paid_operation(client):
    memory = save_memory(client)
    settings = replace(client.app.state.settings, provider='qwen', embedding_model='')
    provider, search = Mock(), Mock()
    worker.process_outbox(client.app.state.db, settings, provider, search)
    provider.embed_with_usage.assert_not_called()
    mid, document, version = search.index.call_args.args
    assert (mid, version) == (memory, 1)
    assert document['content'] and 'embedding' not in document
    with client.app.state.db() as db:
        assert db.scalar(select(Operation.id)) is None
        assert db.scalar(select(Outbox.done))


def test_deletion_between_claim_and_reservation_cancels_embedding(client, monkeypatch):
    memory = save_memory(client)
    initial_usage = client.get('/v1/me').json()['used']
    settings = replace(client.app.state.settings, provider='qwen')
    provider, search = Mock(), Mock()
    provider.embed_with_usage.return_value = ([1., 0.], 3)
    embedding = worker.embedding

    def delete_first(*args, **kwargs):
        assert client.delete(f'/v1/memories/{memory}').status_code == 200
        return embedding(*args, **kwargs)

    monkeypatch.setattr(worker, 'embedding', delete_first)
    worker.process_outbox(client.app.state.db, settings, provider, search)
    provider.embed_with_usage.assert_not_called()
    document = search.index.call_args.args[1]
    assert document['deleted'] and not document['content'] and 'embedding' not in document
    with client.app.state.db() as db:
        assert db.scalar(select(Operation.id)) is None
        for budget in (db.get(SiteBudget, 1), db.scalar(select(User))):
            assert budget.used == initial_usage and budget.reserved == 0


def test_invalid_payload_does_not_block_other_tombstones(client, caplog):
    factory = client.app.state.db
    payload = json.dumps({'owner': 'uid', 'companion': 'cid', 'deleted': True, 'version': 2})
    with factory.begin() as db:
        db.add_all([Outbox(memory='broken', payload='INVALID_PRIVATE_DATA'),
                    Outbox(memory='deleted', payload=payload)])
    search = Mock()
    search.index.side_effect = [RuntimeError('offline'), None]
    worker.process_outbox(factory, client.app.state.settings, None, search)
    with factory.begin() as db:
        broken, valid = db.scalars(select(Outbox).order_by(Outbox.id))
        assert broken.attempts == valid.attempts == 1
        assert not valid.done and valid.payload == payload
        valid.available = 0
    worker.process_outbox(factory, client.app.state.settings, None, search)
    assert search.index.call_count == 2
    assert 'INVALID_PRIVATE_DATA' not in caplog.text
    with factory() as db:
        delivered = db.scalar(select(Outbox).where(Outbox.memory == 'deleted'))
        assert delivered.done and not delivered.payload


@pytest.mark.parametrize('failed', [False, True])
def test_old_worker_cannot_overwrite_new_lease(client, failed):
    memory = save_memory(client)
    factory = client.app.state.db
    new_lease = time.time() + 240

    def reclaim(*args):
        with factory.begin() as db:
            db.execute(update(Outbox).where(Outbox.memory == memory)
                .values(available=new_lease, attempts=3))
        if failed:
            raise TimeoutError()

    search = Mock()
    search.index.side_effect = reclaim
    worker.process_outbox(factory, client.app.state.settings, None, search)
    with factory() as db:
        job = db.scalar(select(Outbox))
        assert not job.done and job.available == new_lease and job.attempts == 3


def test_retention_rechecks_candidates_and_emits_only_actual_expiries(client):
    login(client)
    cid = companion(client)
    factory = client.app.state.db
    with factory.begin() as db:
        owner = db.scalar(select(User.id))
        for mid in ['archived', 'extended', 'removed', 'expired']:
            db.add(Message(id=mid, owner=owner, companion=cid, role='user', content=mid, expires=1))
        db.add(Memory(owner=owner, companion=cid, source='expired', content='saved'))

    # Apply competing changes after the candidate read, just before the owner lock.
    locks = []
    def before_owner_lock(state):
        if state.is_select and state.bind_mapper.class_ is User:
            locks.append(True)
            db = state.session
            db.execute(update(Message).where(Message.id == 'archived').values(archived=True))
            db.execute(update(Message).where(Message.id == 'extended').values(expires=time.time()+600))
            db.execute(delete(Message).where(Message.id == 'removed'))

    event.listen(factory, 'do_orm_execute', before_owner_lock)
    try:
        worker.purge_expired(factory)
    finally:
        event.remove(factory, 'do_orm_execute', before_owner_lock)
    assert len(locks) == 1
    with factory() as db:
        assert set(db.scalars(select(Message.id))) == {'archived', 'extended'}
        assert db.scalar(select(Memory.content)) == 'saved'
        assert list(db.scalars(select(Event.entity).where(Event.kind == 'message.expired'))) == ['expired']
