"""Bounded context packing. Provider-reported usage remains billing authority."""
import json
import math
from bisect import insort
from dataclasses import dataclass
from heapq import merge


class TokenCounter:
    def __init__(self, tokenizer_path: str = ''):
        self.tokenizer = None
        if tokenizer_path:
            from tokenizers import Tokenizer
            self.tokenizer = Tokenizer.from_file(tokenizer_path)
            # A saved tokenizer must never silently truncate or pad counts.
            self.tokenizer.no_truncation()
            self.tokenizer.no_padding()

    def count(self, text: str) -> int:
        if self.tokenizer is None:
            return len(text.encode('utf-8'))
        return len(self.tokenizer.encode(text, add_special_tokens=False).ids)

    def messages(self, messages: list[dict[str, str]]) -> int:
        # JSON/roles + a margin; this is not the provider's hidden chat template.
        return self.count(json.dumps(messages, ensure_ascii=False)) + 256


@dataclass(frozen=True)
class ContextItem:
    key: str
    text: str
    tokens: int
    utility: float


def _validate(items, budget, max_items):
    if type(budget) is not int or not 0 <= budget <= 8192 or type(max_items) is not int or not 0 <= max_items <= 10:
        raise ValueError('Invalid context budget or item limit')
    if len(items) > 500 or len({item.key for item in items}) != len(items):
        raise ValueError('Context candidates must have unique keys and number at most 500')
    for item in items:
        if (type(item.tokens) is not int or item.tokens <= 0 or not math.isfinite(item.utility)
                or item.utility < 0):
            raise ValueError('Invalid context item cost or utility')


def select_greedy(items: list[ContextItem], budget: int, max_items: int) -> list[ContextItem]:
    """Take highest utility/token ratio first; ties follow retrieval rank."""
    _validate(items, budget, max_items)
    selected, used = [], 0
    for index in sorted(range(len(items)), key=lambda i: (-items[i].utility / items[i].tokens, i)):
        item = items[index]
        if len(selected) < max_items and item.utility > 0 and used + item.tokens <= budget:
            selected.append(index)
            used += item.tokens
    return [items[i] for i in sorted(selected)]


def _extend(frontier, item, index, budget):
    for cost, (negative_score, chosen) in frontier:
        if cost + item.tokens > budget:
            break
        yield cost + item.tokens, (negative_score - item.utility, chosen + (index,))


def select_knapsack(items: list[ContextItem], budget: int, max_items: int) -> list[ContextItem]:
    """Exact 0/1 knapsack, storing only capacities where the best choice changes."""
    _validate(items, budget, max_items)
    if not budget or not max_items:
        return []
    # Each frontier is sorted by cost, then (-utility, original indices).
    # At equal cost the best candidate comes first, including rank tie-breaks.
    frontiers = [[(0, (0.0, ()))]]
    for index, item in enumerate(items):
        if item.tokens > budget or item.utility <= 0:
            continue
        if len(frontiers) <= max_items:
            frontiers.append(frontiers[-1])
        # Descending counts ensure a candidate is used at most once. Any state
        # already matched or beaten at a lower cost cannot help a later item.
        for count in range(len(frontiers) - 1, 0, -1):
            additions = _extend(frontiers[count - 1], item, index, budget)
            improved = []
            for state in merge(frontiers[count], additions):
                if not improved or state[1] < improved[-1][1]:
                    improved.append(state)
            frontiers[count] = improved
    _, (_, chosen) = frontiers[-1][-1]
    return [items[i] for i in chosen]


def select_memories(memories, settings, counter, base_prompt):
    if not memories or not settings.memory_token_budget:
        return []
    available = 24000 - settings.max_output - counter.messages(base_prompt)
    budget = max(0, min(settings.memory_token_budget, available))
    if not budget:
        return []
    exact = settings.context_selection == 'dp'
    limit = settings.memory_limit
    prefix = min(limit, len(memories))
    separator_cost = counter.count(', ')
    items = []
    cheapest = []
    for rank, memory in enumerate(memories):
        excerpt = memory.content[:400]
        # Memories are JSON inside the system message, itself serialized as JSON.
        serialized = json.dumps(json.dumps(excerpt, ensure_ascii=False), ensure_ascii=False)
        cost = max(1, counter.count(serialized) + separator_cost)
        if exact:
            # If K higher ranks cost no more, any set of at most K containing
            # this item can improve by swapping in one of those unused ranks.
            if len(cheapest) == limit and cost >= cheapest[-1]:
                continue
            insort(cheapest, cost)
            if len(cheapest) > limit:
                cheapest.pop()
        items.append(ContextItem(memory.id, excerpt, cost, 1.0 / (rank + 1)))
        # No later item can improve on a feasible prefix of the highest ranks.
        if exact and rank + 1 == prefix and sum(cheapest) <= budget:
            return memories[:prefix]
    selector = select_knapsack if exact else select_greedy
    selected = selector(items, budget, limit)
    keys = {item.key for item in selected}
    return [memory for memory in memories if memory.id in keys]
