"""Check indexed SQLite recall against the uncached ranking on the same data."""
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import retrieval
from app.models import Base, Memory


def memory(mid, text, owner='one', companion='fox'):
    return Memory(id=mid, source='source-' + mid, owner=owner, companion=companion, content=text)


@pytest.fixture
def db():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all([
            memory('c', '花猫 green TEA'), memory('a', '绿茶 green tea'),
            memory('b', '  绿茶  ＧＲＥＥＮ tea '), memory('d', '我的花猫喝绿茶'),
            memory('e', 'x' * 400 + '花猫 tea'), memory('f', 'tea', owner='two'),
            memory('g', 'tea', companion='owl')])
        session.commit()
        yield session
    engine.dispose()


def recall(db, index, query, *, owner='one', companion='fox', recent=(), limit=10):
    rows = retrieval.local_memories(db, owner, companion, query, limit, recent_ids=recent, index=index)
    return [row.id for row in rows]


@pytest.mark.parametrize('capacity,limit', [(None, None), ('MAX_DOCUMENTS', 2), ('MAX_POSTINGS', 5)])
def test_rank_dedup_recent_and_capacity_fallback(db, monkeypatch, capacity, limit):
    if capacity:
        monkeypatch.setattr(retrieval._Postings, capacity, limit)
    index = retrieval.LocalMemoryIndex()
    for query, expected, options in [
        ('绿茶 green tea', ['a', 'c', 'd'], {}),
        ('猫', ['c', 'd'], {}),
        ('花猫 tea', ['c', 'a', 'd'], {}),
        ('green tea', ['a'], {'limit': 2}),
        ('茶', ['b', 'd'], {'recent': ['source-a']}),
        ('茶', ['a', 'd'], {}),
        ('the !!!', [], {}),
    ]:
        assert recall(db, index, query, **options) == recall(db, None, query, **options) == expected


def test_incremental_reuse_and_partition_isolation(db):
    index = retrieval.LocalMemoryIndex()
    with patch.object(retrieval, '_keywords', wraps=retrieval._keywords) as split:
        assert recall(db, index, 'tea') == ['a', 'c']
        assert split.call_count == 6  # Query and five authorized excerpts.
        assert recall(db, index, 'tea', owner='two') == ['f']
        assert recall(db, index, 'tea', companion='owl') == ['g']
        split.reset_mock()
        assert recall(db, index, '猫') == ['c', 'd']
        assert split.call_count == 1
        row = db.get(Memory, 'c')
        row.version += 1
        row.content = 'orchids'
        db.commit()
        split.reset_mock()
        assert recall(db, index, 'orchids') == ['c']
        assert split.call_count == 2  # Query and the one revised excerpt.
    assert recall(db, index, '猫') == ['d']
    for deleted, text, expected in [(True, '', []), (False, 'orchids', ['c'])]:
        row.deleted, row.content, row.version = deleted, text, row.version + 1
        db.commit()
        assert recall(db, index, 'orchids') == recall(db, None, 'orchids') == expected
    db.delete(row)
    db.commit()
    assert recall(db, index, 'orchids') == []
