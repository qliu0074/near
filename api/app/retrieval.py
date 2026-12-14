import hashlib
import heapq
import json
import math
import os
import re
import unicodedata
from collections import Counter, defaultdict
from functools import lru_cache
from threading import Lock
from fastapi import HTTPException
from sqlalchemy import select
from .billing import metered
from .failures import report
from .models import Memory


# Split runs of Han, kana and Hangul from adjacent words before making bigrams.
_CJK = re.compile(r'([\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af\U00020000-\U0002fa1f]+)')
_COMMON = frozenset('and are can did do for have how is it me my of on the to was what when where with you your'.split())


def _keywords(text, *, include_characters=False):
    terms = set()
    for index, run in enumerate(_CJK.split(unicodedata.normalize('NFKC', text).casefold())):
        if index % 2:
            terms.update(run[i:i+2] for i in range(len(run) - 1))
            if include_characters or len(run) == 1:
                terms.update(run)
        else:
            terms.update(word for word in re.findall(r'[^\W_]+', run) if len(word) > 1 and word not in _COMMON)
    return terms


def _scan(db, allowed, terms, limit):
    include_characters = any(len(term) == 1 for term in terms)
    rows = db.scalars(select(Memory).where(*allowed).execution_options(yield_per=100))

    def matches():
        for row in rows:
            excerpt = row.content[:400]
            overlap = len(terms & _keywords(excerpt, include_characters=include_characters))
            if overlap:
                yield (-overlap, row.id, row)
    return unique_memories(row for _, _, row in heapq.nsmallest(limit, matches()))


class _Postings:
    """One companion's bounded in-memory index. Never retain excerpts or plaintext terms."""
    MAX_DOCUMENTS = 10000
    MAX_POSTINGS = 120000

    def __init__(self):
        self.lock = Lock()
        self._key = os.urandom(16)
        self.documents = {}  # memory ID -> (version, term digests)
        self.postings = defaultdict(set)  # term digest -> matching memory IDs
        self.size = 0

    def _digest(self, term):
        return hashlib.blake2b(term.encode(), key=self._key, digest_size=16).digest()

    def _forget(self, mid):
        _, terms = self.documents.pop(mid)
        self.size -= len(terms)
        for term in terms:
            ids = self.postings[term]
            ids.remove(mid)
            if not ids:
                del self.postings[term]

    def search(self, db, allowed, terms, limit):
        # SQLite remains authoritative even when another process changes data.
        metadata = select(Memory.id, Memory.version).where(*allowed).limit(self.MAX_DOCUMENTS + 1)
        versions = dict(db.execute(metadata).all())
        if len(versions) > self.MAX_DOCUMENTS:
            return _scan(db, allowed, terms, limit)
        for mid in list(self.documents):
            if versions.get(mid) != self.documents[mid][0]:
                self._forget(mid)

        scores = Counter()
        for term in terms:
            scores.update(self.postings.get(self._digest(term), ()))

        missing = [mid for mid in versions if mid not in self.documents]
        for start in range(0, len(missing), 400):
            batch = missing[start:start + 400]
            changed = select(Memory.id, Memory.version, Memory.content).where(*allowed, Memory.id.in_(batch))
            digests = {}
            for mid, version, content in db.execute(changed):
                if version != versions[mid]:
                    continue
                keywords = _keywords(content[:400], include_characters=True)
                # Always score uncached rows, even when the index is full.
                overlap = len(terms & keywords)
                if overlap:
                    scores[mid] = overlap
                if self.size + len(keywords) > self.MAX_POSTINGS:
                    continue
                tokens = []
                for word in keywords:
                    if word not in digests:
                        digests[word] = self._digest(word)
                    token = digests[word]
                    tokens.append(token)
                    self.postings[token].add(mid)
                self.documents[mid] = (version, tokens)
                self.size += len(tokens)

        if not scores:
            return []
        ids = heapq.nsmallest(limit, scores, key=lambda mid: (-scores[mid], mid))
        # Reauthorize and fetch only the top results. A concurrent deletion or
        # revision between the metadata read and this fetch cannot leak text.
        rows = {row.id: row for row in db.scalars(select(Memory).where(*allowed, Memory.id.in_(ids)))
                if row.version == versions[row.id]}
        return unique_memories(rows[mid] for mid in ids if mid in rows)


class LocalMemoryIndex:
    """Keep separate indexes per application and per (owner, companion)."""
    def __init__(self):
        self._partition = lru_cache(maxsize=4)(lambda owner, companion: _Postings())

    def search(self, db, owner, companion, allowed, terms, limit):
        partition = self._partition(owner, companion)
        with partition.lock:
            return partition.search(db, allowed, terms, limit)

    def clear(self):
        self._partition.cache_clear()


def local_memories(db, owner, companion, query, limit, *, recent_ids, index=None):
    """Rank consented SQLite excerpts by distinct keyword overlap."""
    terms = _keywords(query)
    if not terms:
        return []
    allowed = [Memory.owner == owner, Memory.companion == companion, Memory.deleted.is_(False)]
    if recent_ids:
        allowed.append(Memory.source.not_in(recent_ids))
    if index is None:
        return _scan(db, allowed, terms, limit)
    return index.search(db, owner, companion, allowed, terms, limit)


def validate_memories(db, owner, companion, rows):
    if not rows:
        return
    versions = {row.id: row.version for row in rows}
    current = db.execute(select(Memory.id, Memory.version).where(Memory.owner == owner,
        Memory.companion == companion, Memory.deleted.is_(False), Memory.id.in_(versions)))
    if dict(current.all()) != versions:
        raise HTTPException(409, 'Memory changed while preparing reply; please retry')


def embedding(factory, settings, provider, owner, companion, text, key, *, validate=None):
    fingerprint = hashlib.sha256((settings.embedding_model + ':' + str(settings.embedding_dims) + ':' + text).encode()).hexdigest()
    return metered(factory, settings, owner, companion, 'embedding', key + fingerprint,
        len(text.encode('utf-8')) + 128, lambda: provider.embed_with_usage(text), validate=validate)


def query_embedding(factory, settings, provider, owner, companion, text, request_id):
    if settings.provider != 'qwen' or not settings.embedding_model:
        return None
    return embedding(factory, settings, provider, owner, companion, text, 'query:' + request_id)


def unique_memories(memories):
    unique, seen_ids, seen_text = [], set(), set()
    for memory in memories:
        content = memory.content[:400]
        normalized = ' '.join(unicodedata.normalize('NFKC', content).split()).casefold()
        if not normalized or memory.id in seen_ids or normalized in seen_text:
            continue
        seen_ids.add(memory.id)
        seen_text.add(normalized)
        unique.append(memory)
    return unique


def rank_memories(factory, settings, provider, owner, companion, query, request_id, memories, *, limit=True, validate=None):
    """Rerank only database-authorized rows, preserving RRF order on safe failure."""
    unique = unique_memories(memories)
    fallback = unique[:settings.memory_limit] if limit else unique
    if not settings.rerank_enabled or settings.provider != 'qwen' or len(unique) < 2:
        return fallback
    # Conservative byte bounds also cover gte-rerank-v2's 30k request limit.
    # Query tokens are billed once per document. Do not silently truncate queries.
    query_bytes = len(query.encode('utf-8'))
    candidates, documents, amount = [], [], 256
    if query_bytes > 4000:
        return fallback
    for memory in unique[:settings.rerank_candidates]:
        content = memory.content[:400]
        cost = query_bytes + len(content.encode('utf-8'))
        if amount + cost > 30000:
            break
        amount += cost
        candidates.append(memory)
        documents.append(content)
    if len(candidates) < 2:
        return fallback
    fingerprint = hashlib.sha256(json.dumps([settings.rerank_url, settings.rerank_model, query,
        [(m.id, m.version, text) for m, text in zip(candidates, documents)]],
        ensure_ascii=False).encode()).hexdigest()
    try:
        result = metered(factory, settings, owner, companion, 'rerank', request_id + ':' + fingerprint,
            amount, lambda: provider.rerank_with_usage(query, documents), validate=validate)
    except HTTPException as error:
        if error.status_code != 503:
            # Uncertain/pending paid calls retain their reservations; never hide
            # those failures or begin another paid chat on top of them.
            raise
        report('rerank_unavailable', request_id, error)
        return fallback
    try:
        results = result['results']
        if not isinstance(results, list) or not results or len(results) > len(candidates):
            raise ValueError('Invalid rerank result count')
        scores = {}
        for item in results:
            index, score = item['index'], item['relevance_score']
            if (type(index) is not int or not 0 <= index < len(candidates) or index in scores
                    or type(score) not in (int, float) or not 0 <= score <= 1 or not math.isfinite(score)):
                raise ValueError('Invalid rerank index or score')
            scores[index] = score
        ranked = [candidates[i] for i in sorted(scores, key=lambda i: (-scores[i], i))]
        ranked_ids = {m.id for m in ranked}
        ranked.extend(m for m in unique if m.id not in ranked_ids)
        return ranked[:settings.memory_limit] if limit else ranked
    except (KeyError, TypeError, ValueError) as error:
        report('rerank_invalid', request_id, error)
        return fallback
