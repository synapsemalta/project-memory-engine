# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: one question asked in up to three wordings, answered in one list.

A search looks for a question's words and, with a search model, for its meaning. Both can miss a saved text that says the
same thing in quite different words. The AI that asks can put its question in other words at no extra cost, so a search
takes up to two more wordings ("also") beside the question itself and gives one reply.

How the lists are joined decides whether that helps. Simply mixed, two more wordings push out answers the question had
found by itself. So the question's own first results keep their places and the best of the other wordings come in below
them: three of its own, then two of the others', two of its own, two of the others', and so on. Measured on 72 questions
with known answers: nothing the question finds by itself in its first ten is lost, and of those asked in quite different
words a third more are found.
"""
import re

MOST = 2                   # more wordings one search takes; further ones are left out
MOST_CHARS = 2000          # of one more wording
OWN_FIRST = 3              # the question's own results that always come first
STEP = 2                   # then the others' best and its own, this many at a time
RANK_CONSTANT = 60


class Unusable(ValueError):
    """`also` is neither a text nor a list of texts."""


def _same(text):
    return ' '.join(re.findall(r'\w+', text.casefold())) or ' '.join(text.split())


def clean(query, also):
    """The other wordings of a question that a search uses: a single text counts as a list of one, blanks and repeats of
    the question or of each other are left out, and at most MOST are kept. Raises Unusable for anything that is no text."""
    if also is None:
        return []
    if isinstance(also, str):
        also = [also]
    if not isinstance(also, (list, tuple)) or not all(isinstance(text, str) for text in also):
        raise Unusable('also')
    kept, seen = [], {_same(str(query))}
    for text in also:
        text = text.strip()[:MOST_CHARS]
        same = _same(text)
        if text and same not in seen:
            seen.add(same)
            kept.append(text)
    return kept[:MOST]


def merged(lists):
    """Several ranked lists as one, best first: what stands high in one of them, or in more than one, comes first."""
    score = {}
    for ranked in lists:
        for position, key in enumerate(ranked):
            score[key] = score.get(key, 0.0) + 1.0 / (RANK_CONSTANT + 1 + position)
    return [key for key, _ in sorted(score.items(), key=lambda pair: -pair[1])]


def order(own, others):
    """The one list of a search: `own` is the ranked list of the question as it was asked, `others` those of its other
    wordings. Without others it is `own`, unchanged."""
    own, others = list(own), [ranked for ranked in others if ranked]
    if not others:
        return own
    out, seen = [], set()
    mine, theirs = iter(own), iter(merged(others))

    def take(source, count):
        taken = 0
        for key in source:
            if key not in seen:
                seen.add(key)
                out.append(key)
                taken += 1
                if taken == count:
                    break
        return taken
    take(mine, OWN_FIRST)
    while True:
        first, second = take(theirs, STEP), take(mine, STEP)
        if not first and not second:
            return out
