# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: how a search puts what it found in order.

Two signs say that a saved text answers a question: how alike the two are in meaning (the search model's likeness), and
how many of the question's words the text holds. Before 8.3.0 each sign gave a ranked list, and a text's places in the two
lists were added up; a text that shares a few everyday words with the question then stood as high as one that says what
was asked for. Now every text gets one number, made of both signs as they are:

    how far its likeness stands above the average text's, counted in the usual distance from that average
    + WORDS x the share of the question's words it holds (a rare word counts for more than an everyday one)

A question asked in several wordings takes the average of that number over its wordings: a text that fits every wording
well stands above one that fits a single wording by chance. The same number works for every search model, because each
model's likenesses are measured against their own average, and without a search model the words alone decide.

Measured on two private sets of questions with known answers (72 and 105): the right text is among the first ten for
three times as many of the questions asked in quite different words, and no question asked in the text's own words loses
its answer.
"""
import math

WORDS = 4.0          # what holding all of the question's words is worth, in usual distances
UNREAD = 4.3         # a text the search model has not read yet: the likeness texts holding so many of the words usually have
USUAL = 0.06         # the usual distance itself, where too few texts are there to measure it
ENOUGH = 20          # texts from which it is measured
FOUND = 200          # texts the word search hands over for one wording


def shares(conn, table, keys, words, texts, limit=FOUND):
    """{key: the share of `words` it holds} for the texts of an FTS5 table that hold any of them, the best `limit` by the
    word search's own score, which weighs rare words and short texts more. `keys` are the columns that name a text (one:
    its value is the key), `texts` how many the table holds."""
    if not words:
        return {}
    whole = 0.0
    for word in words:
        held = conn.execute('SELECT COUNT(*) FROM %s WHERE %s MATCH ?' % (table, table), ('"%s"' % word,)).fetchone()[0]
        whole += max(1e-6, math.log((texts - held + 0.5) / (held + 0.5)) if texts > held else 0.0)
    rows = conn.execute('SELECT %s, rank FROM %s WHERE %s MATCH ? ORDER BY rank LIMIT ?' % (', '.join(keys), table, table),
                        (' OR '.join('"%s"' % word for word in words), limit)).fetchall()
    return {(row[0] if len(keys) == 1 else tuple(row[:-1])): max(0.0, -row[-1]) / whole for row in rows}


def usual(likenesses):
    """(the average, the usual distance from it) of likenesses of one wording."""
    values = list(likenesses)
    if not values:
        return 0.0, USUAL
    average = math.fsum(values) / len(values)
    if len(values) < ENOUGH:
        return average, USUAL
    distance = math.sqrt(math.fsum((value - average) ** 2 for value in values) / len(values))
    return average, distance if distance > 0.001 else USUAL


def ordered(wordings):
    """[(key, its number)], best first. `wordings` holds, for each wording of the question, (likenesses {key: likeness} or
    None without a search model, (average, usual distance), shares {key: share of the words})."""
    keys = dict.fromkeys(key for likenesses, _, held in wordings for key in (*(likenesses or ()), *held))
    total = dict.fromkeys(keys, 0.0)
    for likenesses, (average, distance), held in wordings:
        for key in total:
            share = held.get(key, 0.0)
            if likenesses is None:
                total[key] += WORDS * share
            elif key in likenesses:
                total[key] += (likenesses[key] - average) / distance + WORDS * share
            else:
                total[key] += (WORDS + UNREAD) * share
    many = len(wordings) or 1
    return sorted(((key, number / many) for key, number in total.items()), key=lambda pair: (-pair[1], pair[0]))
