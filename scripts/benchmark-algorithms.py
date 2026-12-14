"""Time deterministic local search and context packing on synthetic data."""
import hashlib
import json
import os
from pathlib import Path
import random
from statistics import median
import sys
from time import perf_counter
from types import SimpleNamespace

os.environ['NEAR_SKIP_DOTENV'] = '1'
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'api'))

from sqlalchemy import create_engine, insert
from sqlalchemy.orm import Session

from app.context_selection import ContextItem, TokenCounter, select_knapsack, select_memories
from app.models import Base, Memory
from app.retrieval import LocalMemoryIndex, local_memories


def measure(label, operation, repeats=7):
    times = []
    for _ in range(repeats):
        start = perf_counter()
        keys = operation()
        times.append(1000 * (perf_counter() - start))
    digest = hashlib.sha256('|'.join(keys).encode()).hexdigest()[:12]
    print(f'{label:34} {median(times):10.3f} ms   n={repeats}   ids={digest}', flush=True)
    return keys


def benchmark_search():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    topics = ('小提琴', '长跑', 'cocoa', '咖啡', 'lavender', '散步', '音乐', 'orchids')
    with Session(engine) as db:
        for size, previous in [(100, 0), (2000, 100)]:
            db.execute(insert(Memory), [
                dict(id=str(i), source=f's{i}', owner='user', companion='fox',
                     content=f'{i} {topics[i % len(topics)]} · ' +
                     f'周末和朋友一起去公园看花。 A quiet morning in the park {i % 31}. ' * 3)
                for i in range(previous, size)])
            db.commit()

            index = LocalMemoryIndex()

            def query(text, cache=index):
                return [row.id for row in local_memories(db, 'user', 'fox', text, 40,
                        recent_ids=['s2'], index=cache)]

            def cold():
                index.clear()
                return query('小提琴 cocoa')

            measure(f'Search {size}, cold build + query', cold, 5)
            for label, text in [('selective', '小提琴 cocoa'), ('broad', '周末 park')]:
                assert query(text, None) == query(text)
                measure(f'Search {size}, {label} scan', lambda: query(text, None))
                measure(f'Search {size}, {label} indexed', lambda: query(text))
    engine.dispose()


def dense_reference(items, budget, limit):
    """Previous dense recurrence for timing and ordered result comparison only."""
    states = [[(0.0, ()) for _ in range(budget + 1)] for _ in range(limit + 1)]
    for index, item in enumerate(items):
        for count in range(limit, 0, -1):
            for capacity in range(budget, item.tokens - 1, -1):
                score, chosen = states[count - 1][capacity - item.tokens]
                candidate = (score + item.utility, chosen + (index,))
                current = states[count][capacity]
                if candidate[0] > current[0] or (candidate[0] == current[0] and candidate[1] < current[1]):
                    states[count][capacity] = candidate
    return [items[i].key for i in states[limit][budget][1]]


def benchmark_packing():
    for count, budget, limit, runs in [(40, 2048, 5, 7), (120, 4096, 8, 3)]:
        rng = random.Random(73)
        items = [ContextItem(str(i), '', rng.randint(100, 1200), 1 / (i + 1)) for i in range(count)]
        assert sum(item.tokens for item in items[:limit]) > budget
        label = f'{count} items, {budget}, top {limit}'
        baseline = measure(f'Dense {label}', lambda: dense_reference(items, budget, limit), runs)
        result = measure(f'Sparse {label}',
                         lambda: [item.key for item in select_knapsack(items, budget, limit)])
        assert result == baseline
        # Reproduce the same costs with real excerpts and the default byte counter.
        overhead = len(json.dumps(json.dumps(''))) + len(', ')
        rows = []
        for item in items:
            length, tail = divmod(item.tokens - overhead, 3)
            rows.append(SimpleNamespace(id=item.key, content='茶' * length + 'x' * tail))
        settings = SimpleNamespace(context_selection='dp', memory_limit=limit,
                                   memory_token_budget=budget, max_output=512)
        result = measure(f'Ranked {label}',
                         lambda: [row.id for row in select_memories(rows, settings, TokenCounter(), [])])
        assert result == baseline


if __name__ == '__main__':
    benchmark_search()
    benchmark_packing()
