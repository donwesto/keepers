"""Group look-alike faces and match faces to the people the user named. Pure numpy.

Faces are 128-number unit vectors (app/scanner/faces.py); the dot product of two is
their similarity (about 0.1 for strangers, 0.4-0.8 for the same person).

Grouping is average-linkage clustering: two groups merge while the AVERAGE similarity
of all their face pairs is at least GROUP_THRESHOLD. That average follows exactly from
the groups' vector sums (mean of a.b over pairs = sum(A).sum(B) / (|A| |B|)), so no
full face-by-face matrix is ever held -- only each face's closest neighbours decide
which groups are worth comparing. On the user's photos 0.4 gave groups of one person
each; a group then needs a name from the user.

Matching suggests a name for an unnamed face when it is clearly closer to one named
person's faces than to anyone else's.
"""

from __future__ import annotations

import heapq

import numpy as np

GROUP_THRESHOLD = 0.4
NEIGHBOURS = 25  # closest faces per face that may pull groups together
MATCH_THRESHOLD = 0.5  # mean of the 3 best similarities to a person's named faces (0.45 let a few strangers in)
MATCH_MARGIN = 0.05  # ... and this much better than the next person
MATCH_TOP = 3
_BLOCK = 1024


def _neighbour_pairs(x: np.ndarray, threshold: float) -> list[tuple[float, int, int]]:
    pairs = []
    for start in range(0, len(x), _BLOCK):
        sims = x[start:start + _BLOCK] @ x.T
        for row, sim in enumerate(sims):
            i = start + row
            sim[i] = -1.0
            candidates = np.nonzero(sim >= threshold)[0]
            if len(candidates) > NEIGHBOURS:
                candidates = candidates[np.argpartition(-sim[candidates], NEIGHBOURS)[:NEIGHBOURS]]
            pairs.extend((float(sim[j]), min(i, int(j)), max(i, int(j))) for j in candidates)  # repeats are harmless
    return pairs


def group_faces(x: np.ndarray, threshold: float = GROUP_THRESHOLD) -> np.ndarray:
    """Group number per face (0 = the biggest group, ...); x: (n, 128) unit vectors."""
    n = len(x)
    if n == 0:
        return np.empty(0, int)
    sums = x.astype(np.float64).copy()
    counts = np.ones(n)
    alive = np.ones(n, bool)
    version = np.zeros(n, int)
    neighbours: list[set[int]] = [set() for _ in range(n)]
    for _sim, i, j in _neighbour_pairs(x.astype(np.float32), threshold):
        neighbours[i].add(j)
        neighbours[j].add(i)
    members = {i: [i] for i in range(n)}

    def best_neighbour(a: int) -> tuple[float, int]:
        if not neighbours[a]:
            return -1.0, -1
        ids = np.fromiter(neighbours[a], int, len(neighbours[a]))
        sims = (sums[ids] @ sums[a]) / (counts[ids] * counts[a])
        k = int(np.argmax(sims))
        return float(sims[k]), int(ids[k])

    # One entry per group: its best partner's similarity. Merging only ever lowers a
    # group's average similarity to others, so an entry that is out of date is simply
    # recomputed when it comes up (and put back if it got worse).
    heap = []
    for a in range(n):
        sim, _ = best_neighbour(a)
        if sim >= threshold:
            heap.append((-sim, a, 0))
    heapq.heapify(heap)
    while heap:
        neg, a, va = heapq.heappop(heap)
        if not alive[a] or va != version[a]:
            continue
        sim, b = best_neighbour(a)
        if sim < threshold:
            continue
        if sim < -neg - 1e-9:
            heapq.heappush(heap, (-sim, a, va))
            continue
        sums[a] += sums[b]
        counts[a] += counts[b]
        alive[b] = False
        version[a] += 1
        members[a].extend(members.pop(b))
        neighbours[a] = (neighbours[a] | neighbours[b]) - {a, b}
        for k in neighbours[b] - {a}:
            neighbours[k].discard(b)
            neighbours[k].add(a)
        neighbours[b] = set()
        sim, _ = best_neighbour(a)
        if sim >= threshold:
            heapq.heappush(heap, (-sim, a, version[a]))
    labels = np.empty(n, int)
    for number, group in enumerate(sorted(members.values(), key=lambda m: (-len(m), m[0]))):
        labels[group] = number
    return labels


def ranked_people(candidates: np.ndarray, named: np.ndarray, named_people: np.ndarray,
                  rejected: list[set[int]] | None = None, top: int = 2) -> list[list[tuple[int, float]]]:
    """The `top` most similar people per candidate face, best first, as (person id,
    score). A person's score is the mean of their MATCH_TOP closest named faces. People
    the user said a face is not (rejected[i]) are left out."""
    if len(candidates) == 0:
        return []
    if len(named) == 0:
        return [[] for _ in range(len(candidates))]
    # Each person's named faces side by side, so their similarities are one slice.
    by_person = np.argsort(named_people, kind="stable")
    named, named_people = named[by_person], np.asarray(named_people)[by_person]
    people, firsts = np.unique(named_people, return_index=True)
    bounds = list(zip(firsts, [*firsts[1:], len(named_people)]))
    people_ids = [int(p) for p in people]
    results = []
    for start in range(0, len(candidates), _BLOCK):
        sims = candidates[start:start + _BLOCK] @ named.T
        rows = np.arange(len(sims))
        scores = np.full((len(sims), len(people)), -1.0)
        for col, (first, end) in enumerate(bounds):
            # The mean of the k best, found by taking the best k times (this runs after
            # every naming click over every open face; sorting each person's similarities
            # made that take seconds). `own` is a view: its columns are this person's
            # only, so blanking the ones taken out leaves the other people untouched.
            own = sims[:, first:end]
            k = min(MATCH_TOP, end - first)
            total = np.zeros(len(sims))
            for _ in range(k):
                best = own.argmax(axis=1)
                total += own[rows, best]
                own[rows, best] = -np.inf
            scores[:, col] = total / k
        orders = np.argsort(-scores, axis=1, kind="stable")
        for row, order in enumerate(orders):
            excluded = rejected[start + row] if rejected else None
            if excluded:
                order = [c for c in order if people_ids[c] not in excluded]
            results.append([(people_ids[c], float(scores[row, c])) for c in order[:top]])
    return results


def match_people(candidates: np.ndarray, named: np.ndarray, named_people: np.ndarray,
                 rejected: list[set[int]] | None = None) -> list[tuple[int | None, float]]:
    """(person id or None, score) per candidate face. named: (m, 128) faces the user
    named, named_people: (m,) their person ids. A person the user said a face is not
    (rejected[i]) is never suggested for it."""
    results = []
    for ranked in ranked_people(candidates, named, named_people, rejected):
        if not ranked:
            results.append((None, 0.0))
            continue
        best = ranked[0][1]
        second = ranked[1][1] if len(ranked) > 1 else -1.0
        ok = best >= MATCH_THRESHOLD and best - second >= MATCH_MARGIN
        results.append((ranked[0][0] if ok else None, best))
    return results
