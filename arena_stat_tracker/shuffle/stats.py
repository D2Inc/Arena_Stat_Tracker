"""Small, dependency-free probability helpers for the shuffle checks.

Everything here is exact counting (hypergeometric) or standard large-sample tests, written
out so the project keeps no numeric dependencies.
"""

from __future__ import annotations

import math
from typing import Iterable, Sequence


def comb(n: int, k: int) -> int:
    return math.comb(n, k) if 0 <= k <= n else 0


def hypergeom_pmf(k: int, pop: int, succ: int, draws: int) -> float:
    """P(exactly k successes) drawing ``draws`` cards from ``pop`` with ``succ`` successes."""
    if draws > pop or draws < 0:
        return 0.0
    return comb(succ, k) * comb(pop - succ, draws - k) / comb(pop, draws)


def hypergeom_dist(pop: int, succ: int, draws: int) -> list[float]:
    return [hypergeom_pmf(k, pop, succ, draws) for k in range(draws + 1)]


def smoothed_opener_dist(deck: int, lands: int, hand: int = 7) -> list[float]:
    """Land count of a Bo1 opening hand under Arena's "draw two, keep the closer" rule.

    Arena draws two hands and keeps the one whose land share is closer to the deck's.
    Ties are assumed to be a coin flip.
    """
    p = hypergeom_dist(deck, lands, hand)
    target = hand * lands / deck
    d = [abs(k - target) for k in range(hand + 1)]
    out = []
    for k in range(hand + 1):
        farther = sum(p[j] for j in range(hand + 1) if d[j] > d[k] + 1e-12)
        tied = sum(p[j] for j in range(hand + 1) if abs(d[j] - d[k]) <= 1e-12)
        out.append(2 * p[k] * farther + p[k] * tied)
    return out


def mean_var(dist: Sequence[float]) -> tuple[float, float]:
    m = sum(k * p for k, p in enumerate(dist))
    v = sum((k - m) ** 2 * p for k, p in enumerate(dist))
    return m, v


def normal_sf(z: float) -> float:
    return 0.5 * math.erfc(z / math.sqrt(2))


def two_sided_p(z: float) -> float:
    return min(1.0, 2 * normal_sf(abs(z)))


def z_from(observed: float, expected: float, variance: float) -> float:
    if variance <= 0:
        return 0.0
    return (observed - expected) / math.sqrt(variance)


def poisson_binomial_test(outcomes: Iterable[int], probs: Iterable[float]) -> dict:
    """Did events happen more or less often than their individual probabilities say?

    ``outcomes`` are 0/1, ``probs`` the fair-shuffle chance of each. Uses the normal
    approximation of the sum of independent Bernoulli trials.
    """
    obs = exp = var = 0.0
    n = 0
    for o, p in zip(outcomes, probs):
        obs += o
        exp += p
        var += p * (1 - p)
        n += 1
    z = z_from(obs, exp, var)
    return {"n": n, "observed": obs, "expected": exp, "z": z, "p": two_sided_p(z), "sd": math.sqrt(var)}


def sum_test(values: Iterable[tuple[float, float, float]]) -> dict:
    """Sum of independent quantities, each given as (observed, mean, variance)."""
    obs = exp = var = 0.0
    n = 0
    for o, m, v in values:
        obs += o
        exp += m
        var += v
        n += 1
    z = z_from(obs, exp, var)
    return {"n": n, "observed": obs, "expected": exp, "z": z, "p": two_sided_p(z), "sd": math.sqrt(var)}


def _gammainc_lower_reg(a: float, x: float) -> float:
    """Regularized lower incomplete gamma P(a, x) (Numerical Recipes style)."""
    if x <= 0:
        return 0.0
    gln = math.lgamma(a)
    if x < a + 1:
        ap, s, d = a, 1.0 / a, 1.0 / a
        for _ in range(1000):
            ap += 1
            d *= x / ap
            s += d
            if abs(d) < abs(s) * 1e-14:
                break
        return s * math.exp(-x + a * math.log(x) - gln)
    b = x + 1 - a
    c = 1e300
    d = 1 / b
    h = d
    for i in range(1, 1000):
        an = -i * (i - a)
        b += 2
        d = an * d + b
        d = 1e-300 if abs(d) < 1e-300 else d
        c = b + an / c
        c = 1e-300 if abs(c) < 1e-300 else c
        d = 1 / d
        delta = d * c
        h *= delta
        if abs(delta - 1) < 1e-14:
            break
    return 1 - math.exp(-x + a * math.log(x) - gln) * h


def chi2_sf(x: float, df: int) -> float:
    if df <= 0:
        return 1.0
    return max(0.0, 1 - _gammainc_lower_reg(df / 2, x / 2))


def chi_square(observed: Sequence[float], expected: Sequence[float], min_expected: float = 5.0) -> dict:
    """Goodness of fit. Cells with small expected counts are pooled into one cell."""
    cells: list[tuple[float, float]] = []
    pool_o = pool_e = 0.0
    for o, e in zip(observed, expected):
        if e < min_expected:
            pool_o += o
            pool_e += e
        else:
            cells.append((o, e))
    if pool_e > 0:
        cells.append((pool_o, pool_e))
    # A pooled cell that's still tiny: merge it into the smallest other cell.
    if len(cells) > 1 and cells[-1][1] < min_expected and pool_e > 0:
        o, e = cells.pop()
        i = min(range(len(cells)), key=lambda j: cells[j][1])
        cells[i] = (cells[i][0] + o, cells[i][1] + e)
    stat = sum((o - e) ** 2 / e for o, e in cells if e > 0)
    df = len(cells) - 1
    return {"cells": len(cells), "df": df, "chi2": stat, "p": chi2_sf(stat, df) if df > 0 else 1.0}


def two_proportion(w1: int, n1: int, w2: int, n2: int) -> dict:
    """Is rate w1/n1 different from w2/n2? (pooled z test)"""
    if n1 == 0 or n2 == 0:
        return {"z": 0.0, "p": 1.0}
    p = (w1 + w2) / (n1 + n2)
    var = p * (1 - p) * (1 / n1 + 1 / n2)
    z = z_from(w1 / n1, w2 / n2, var) if var > 0 else 0.0
    return {"z": z, "p": two_sided_p(z)}


def needed_trials(p: float, shift: float, alpha_z: float = 1.96, power_z: float = 0.84) -> int:
    """Trials needed to notice a rate moving from p by ``shift`` (5% test, 80% power)."""
    if shift <= 0 or not 0 < p < 1:
        return 0
    return math.ceil(((alpha_z + power_z) ** 2) * p * (1 - p) / shift ** 2)
