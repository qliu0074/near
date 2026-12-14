"""Leased outbox delivery with metered, idempotent embedding calls."""
import json
import time
from celery import Celery
from sqlalchemy import create_engine, select, delete, insert, update
from sqlalchemy.orm import sessionmaker
from .config import Settings
from .models import Outbox, Memory, Message, Call, Event, LoginCode, Session, User, Operation, RateBucket
from .providers import Provider
from .retrieval import embedding
from .search import Search
from .failures import report

settings = Settings()
settings.validate()
celery = Celery('near', broker=settings.redis_url)
celery.conf.update(task_serializer='json', accept_content=['json'], result_serializer='json',
    task_acks_late=True, worker_prefetch_multiplier=1,
    beat_schedule={'outbox': {'task': 'near.sync', 'schedule': 10.0},
                   'retention': {'task': 'near.retention', 'schedule': 300.0}})
factory = sessionmaker(create_engine(settings.database_url, pool_pre_ping=True), expire_on_commit=False)


class _MemoryChanged(Exception):
    """A queued version is no longer authorized for indexing."""


def _prepare_memory(db_factory, config, provider, memory_id, document):
    def require_current(db):
        current = db.scalar(select(Memory.id).where(
            Memory.id == memory_id, Memory.owner == document['owner'],
            Memory.companion == document['companion'], Memory.deleted.is_(False),
            Memory.version == document['version']))
        if current is None:
            raise _MemoryChanged

    vector = None
    try:
        if config.provider == 'qwen' and config.embedding_model:
            vector = embedding(db_factory, config, provider, document['owner'], document['companion'],
                document['content'], f'memory:{memory_id}:{document["version"]}', validate=require_current)
        # A cached vector skips admission. Deletion can also win after settlement.
        with db_factory() as db:
            require_current(db)
    except _MemoryChanged:
        return {**document, 'content': '', 'deleted': True}
    if vector is not None:
        document.update(embedding=vector, embedding_model=config.embedding_model)
    return document


def process_outbox(db_factory, config, provider, search):
    with db_factory() as db:
        ids = list(db.scalars(select(Outbox.id).where(Outbox.done.is_(False),
            Outbox.available <= time.time(), Outbox.attempts < 10).order_by(Outbox.id).limit(30)))
    for job_id in ids:
        with db_factory.begin() as db:
            now = time.time()
            lease = now + 120
            claimed = db.execute(update(Outbox).where(Outbox.id == job_id, Outbox.done.is_(False),
                Outbox.attempts < 10, Outbox.available <= now).values(available=lease)).rowcount
            if not claimed:
                continue
            job = db.get(Outbox, job_id)
            memory_id, payload, attempts = job.memory, job.payload, job.attempts
            if not payload:
                memory = db.get(Memory, memory_id)
                if not memory:
                    job.done = True
                    continue
                document = {'owner': memory.owner, 'companion': memory.companion, 'content': memory.content,
                            'deleted': memory.deleted, 'version': memory.version}
        # A slow worker must not overwrite the result of a more recent claim.
        leased_job = update(Outbox).where(Outbox.id == job_id, Outbox.done.is_(False), Outbox.available == lease)
        try:
            if payload:
                tombstone = json.loads(payload)
                if tombstone['deleted'] is not True:
                    raise ValueError('Expected a deletion tombstone')
                document = {'owner': tombstone['owner'], 'companion': tombstone['companion'],
                            'content': '', 'deleted': True, 'version': tombstone['version']}
            elif not document['deleted']:
                document = _prepare_memory(db_factory, config, provider, memory_id, document)
            search.index(memory_id, document, document['version'])
            with db_factory.begin() as db:
                db.execute(leased_job.values(done=True, payload=''))
        except Exception as error:
            report('memory_sync_failed', job_id, error)
            attempts += 1
            with db_factory.begin() as db:
                changed = db.execute(leased_job.values(attempts=attempts,
                    available=time.time() + min(3600, 2 ** attempts))).rowcount
            if changed and attempts == 10:
                report('memory_sync_paused', job_id, error)
            elif changed and attempts == 5:
                report('memory_sync_needs_attention', job_id, error)


@celery.task(name='near.sync')
def sync():
    if settings.es_url:
        process_outbox(factory,settings,Provider(settings),Search(settings))


def _expire_messages(db, now):
    expired = (Message.expires <= now, Message.archived.is_(False))
    candidates = db.execute(select(Message.owner, Message.id).where(*expired)
        .order_by(Message.owner, Message.id).limit(1000)).all()
    if not candidates:
        return
    # Serialize event insertion with the API once per batch, in owner order.
    owners = set(db.scalars(select(User.id).where(User.id.in_({owner for owner, _ in candidates}))
        .order_by(User.id).with_for_update()))
    ids = [mid for owner, mid in candidates if owner in owners]
    if not ids:
        return
    # A concurrent archive, extension or deletion may have won before the locks.
    # Emit only for actual deletions. Explicitly promoted memories survive expiry.
    removed = db.execute(delete(Message).where(Message.id.in_(ids), *expired)
        .returning(Message.owner, Message.id)).all()
    if removed:
        db.execute(insert(Event), [
            {'owner': owner, 'kind': 'message.expired', 'entity': mid} for owner, mid in removed])


def purge_expired(db_factory):
    with db_factory.begin() as db:
        now = time.time()
        _expire_messages(db, now)
        db.execute(update(Call).where(Call.created < now-259200,
            Call.status == 'complete').values(reply='', status='redacted'))
        db.execute(update(Operation).where(Operation.created < now-259200,
            Operation.status == 'complete').values(result='',status='redacted'))
        db.execute(delete(LoginCode).where(LoginCode.expires < now))
        db.execute(delete(Session).where(Session.expires < now))
        db.execute(delete(RateBucket).where(RateBucket.expires < now))


@celery.task(name='near.retention')
def retention():
    purge_expired(factory)


def retry_outbox(db_factory, job_id):
    """Resume only a paused job, preserving its payload and idempotency keys."""
    with db_factory.begin() as db:
        changed = db.execute(update(Outbox).where(Outbox.id == job_id,
            Outbox.done.is_(False), Outbox.attempts >= 10)
            .values(attempts=0, available=time.time())).rowcount
        if not changed:
            raise ValueError('Job is not paused or does not exist')


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('command',choices=['init-index','reindex','local','retry-outbox'])
    parser.add_argument('--job-id', type=int)
    args = parser.parse_args()
    if args.command == 'retry-outbox':
        if args.job_id is None:
            parser.error('retry-outbox requires --job-id from the paused-job log')
        retry_outbox(factory, args.job_id)
        print('Paused job queued again with its original payload.')
    elif args.command == 'init-index':
        Search(settings).create_index()
    elif args.command == 'local':
        if settings.environment != 'development':
            raise RuntimeError('The local worker is only for development; use Celery in production')
        try:
            while True:
                retention()
                sync()
                time.sleep(10)
        except KeyboardInterrupt:
            pass
    else:
        with factory.begin() as db:
            for memory_id in db.scalars(select(Memory.id)):
                db.add(Outbox(memory=memory_id))
        print('Reindex jobs queued')
