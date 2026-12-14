"""Compare context selection to an independent exhaustive oracle on small inputs."""
from itertools import combinations
from random import Random

import pytest

from app.context_selection import ContextItem, select_knapsack


def exhaustive(items, budget, limit):
    eligible = [i for i, item in enumerate(items) if item.utility > 0]
    best = (0.0, ())
    for count in range(1, min(limit, len(eligible)) + 1):
        for indices in combinations(eligible, count):
            if sum(items[i].tokens for i in indices) > budget:
                continue
            # Match the selector's left-to-right floating point additions.
            score = 0.0
            for i in indices:
                score += items[i].utility
            best = min(best, (-score, indices))
    return [items[i] for i in best[1]]


@pytest.mark.parametrize('reciprocal', [False, True])
def test_exact_selection_matches_exhaustive_subsets(reciprocal):
    rng = Random(683)
    for _ in range(120):
        items = [ContextItem(str(i), '', rng.randint(1, 17),
                             1.0 / (i + 1) if reciprocal else rng.randint(0, 5))
                 for i in range(rng.randint(0, 9))]
        budget, limit = rng.randint(0, 40), rng.randint(0, 10)
        expected = exhaustive(items, budget, limit)
        selected = select_knapsack(items, budget, limit)
        assert selected == expected, (items, budget, limit)
        assert len({item.key for item in selected}) == len(selected) <= limit
        assert sum(item.tokens for item in selected) <= budget


@pytest.mark.parametrize('costs,values,budget,expected', [
    # A pricier equal-score prefix can still win a tie after extending it.
    ([4, 1, 2], [7, 7, 9], 6, [0, 2]),
    ([4, 1, 2], [7, 7, 9], 5, [1, 2]),
    # Lexicographic order applies across subset sizes in both directions.
    ([2, 2, 4], [2, 2, 4], 4, [0, 1]),
    ([4, 2, 2], [4, 2, 2], 4, [0]),
    ([1, 1, 8], [0, 5, 9], 2, [1]),
])
def test_ties_follow_original_rank(costs, values, budget, expected):
    # Reverse the key order so sorting by key cannot satisfy the rank check.
    items = [ContextItem(key, '', cost, value) for key, cost, value in zip('zyx', costs, values)]
    assert select_knapsack(items, budget, 2) == [items[i] for i in expected]


def test_reciprocal_rank_preserves_ordered_float_comparisons():
    # Ranks (1, 3, 12) and (1, 4, 6) both total 17/12 mathematically.
    # Ordered float addition gives the latter a one-ULP lead.
    costs = {1: 1, 3: 5, 4: 3, 6: 3, 12: 1}
    items = [ContextItem(str(rank), '', costs.get(rank, 8), 1.0 / rank) for rank in range(1, 13)]
    assert [item.key for item in select_knapsack(items, 7, 3)] == ['1', '4', '6']


def test_candidate_count_and_budget_boundaries():
    items = [ContextItem(str(i), '', 1, i + 1) for i in range(500)]
    assert select_knapsack(items, 10, 10) == items[-10:]
    exact = ContextItem('exact', '', 8192, 1)
    oversized = ContextItem('oversized', '', 8193, 2)
    assert select_knapsack([oversized, exact], 8192, 10) == [exact]
