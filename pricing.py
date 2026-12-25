"""What your Claude Code tokens would cost at Anthropic's public API prices.

Source: https://platform.claude.com/docs/en/about-claude/pricing (checked 2026-12-25).
USD per million tokens: (input, output, cache read). Cache writes follow from the
input price: 1.25x for the 5-minute cache, 2x for the 1-hour cache.
"""
import re

PRICES = {
    'fable-5-2':  (8, 40, 0.20),   'mythos-5-2': (8, 40, 0.20),
    'fable-5-1':  (10, 50, 0.25),  'mythos-5-1': (10, 50, 0.25),
    'fable-5':    (10, 50, 1.00),  'mythos-5':   (10, 50, 1.00),
    'opus-5-6':   (4, 20, 0.20),   'opus-5-5':   (4, 20, 0.20),
    'opus-5':     (5, 25, 0.50),   'opus-4-8':   (5, 25, 0.50),
    'opus-4-7':   (5, 25, 0.50),   'opus-4-6':   (5, 25, 0.50),
    'opus-4-5':   (5, 25, 0.50),   'opus-4-1':   (15, 75, 1.50),
    'opus-4':     (15, 75, 1.50),
    'sonnet-5-6': (2, 10, 0.10),   'sonnet-5-5': (2, 10, 0.10),
    'sonnet-5':   (2, 10, 0.20),   'sonnet-4-6': (3, 15, 0.30),
    'sonnet-4-5': (3, 15, 0.30),   'sonnet-4':   (3, 15, 0.30),
    'haiku-5-5':  (0.10, 0.50, 0.01),
    'haiku-4-5':  (1, 5, 0.10),
}
WRITE_5M, WRITE_1H = 1.25, 2.0

# Requests billed at a multiple of every rate above
FAST = 2                                 # fast mode
LONG = {'haiku-5-5': (100_000, 5)}       # prompts over N tokens


def _key(model):
    return re.sub(r'(\[.*\]|-\d{8})+$', '', model).replace('claude-', '', 1)


def multiplier(model, prompt_tokens, speed):
    """How many times the base rates one request is billed at."""
    limit, times = LONG.get(_key(model), (None, 1))
    n = times if limit and prompt_tokens > limit else 1
    return n * (FAST if speed == 'fast' else 1)


def cost(model, inp, out, read, write_5m, write_1h):
    """USD at base rates, or None if we have no price for this model."""
    p = PRICES.get(_key(model))
    if p is None:
        return None
    return (inp * p[0] + out * p[1] + read * p[2]
            + (write_5m * WRITE_5M + write_1h * WRITE_1H) * p[0]) / 1e6
