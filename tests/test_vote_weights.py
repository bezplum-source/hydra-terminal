"""Glosowanie wazone (glowny sygnal od 14.12.2026) - hydra_signals/vote_weights.py."""

import math
import random

import pytest

from hydra_signals import vote_weights as vw

DAY = 86400


def _check_limits(w):
    n = len(w)
    assert sum(w.values()) == pytest.approx(1.0, abs=1e-9)
    cap, floor = max(vw.MAX_WEIGHT, 1 / n), min(vw.MIN_WEIGHT, 1 / n)
    assert all(floor - 1e-7 <= v <= cap + 1e-7 for v in w.values())
    fams = {}
    for k, v in w.items():
        fams.setdefault(vw.family_of(k), []).append(k)
    fc = vw._feasible_family_cap(fams, cap, vw.FAMILY_MAX)
    for mem in fams.values():
        assert sum(w[k] for k in mem) <= fc + 1e-7


def test_apply_limits_respects_strategy_and_family_caps_together():
    # prototyp z 14.12 przepuszczal stablecoiny ponad 20% - oba limity naraz
    raw = {k: 1.0 for k in vw.FAMILIES}
    raw.update({"stables7": 50.0, "trendstables": 40.0, "trend14": 30.0, "btc14": 30.0, "pullback": 30.0})
    w = vw.apply_limits(raw)
    _check_limits(w)
    assert w["stables7"] == pytest.approx(0.20) and w["trendstables"] == pytest.approx(0.20)
    trend = sum(v for k, v in w.items() if vw.family_of(k) == "trend")
    assert trend == pytest.approx(0.40)
    assert min(w.values()) >= vw.MIN_WEIGHT - 1e-9


def test_apply_limits_random_inputs_always_valid():
    rnd = random.Random(7)
    keys = list(vw.FAMILIES)
    for _ in range(500):
        sub = rnd.sample(keys, rnd.randint(1, len(keys)))
        raw = {k: rnd.lognormvariate(0, rnd.choice([0.3, 1.0, 3.0])) for k in sub}
        _check_limits(vw.apply_limits(raw))


def test_apply_limits_keeps_order_and_handles_single_family():
    w = vw.apply_limits({"trend14": 3.0, "btc14": 2.0, "pullback": 1.0})
    # tylko jedna rodzina gra (poczatek historii) - limit rodziny musi ustapic
    assert sum(w.values()) == pytest.approx(1.0)
    assert w["trend14"] >= w["btc14"] >= w["pullback"]
    assert vw.apply_limits({}) == {}


def test_raw_weight_uses_maturity_and_recent_result():
    assert vw.raw_weight(0.0, 10, 0.0) == 1.0
    # mloda strategia: wynik od poczatku liczy sie proporcjonalnie do dni gry
    assert vw.raw_weight(50.0, 45, 0.0) == pytest.approx(math.exp(50 * 0.5 / 25))
    assert vw.raw_weight(50.0, 200, 0.0) == pytest.approx(math.exp(2.0))
    assert vw.raw_weight(0.0, 200, -10.0) == pytest.approx(math.exp(-1.0))


def test_result_at_and_relative_change():
    curve = [[100, 1, 0.0], [200, 2, 10.0], [300, 3, 21.0]]
    assert vw.result_at(curve, 50) == 0.0
    assert vw.result_at(curve, 250) == 10.0
    assert vw.result_at(curve, 999) == 21.0
    assert vw.relative_change(21.0, 10.0) == pytest.approx(10.0)


def test_weights_at_only_uses_strategies_that_already_played():
    t0 = 1_790_000_000
    curves = {
        "stables7": [[t0 + d * DAY, 0, d * 0.5] for d in range(100)],  # +0,5 pkt dziennie
        "taker24": [[t0 + d * DAY, 0, -d * 0.3] for d in range(100)],
        "optskew": [[t0 + d * DAY, 0, 0.0] for d in range(100)],
        "trend14": [[t0 + d * DAY, 0, 0.0] for d in range(100)],
        "hydra": [[t0 + d * DAY, 0, 0.0] for d in range(100)],
        "btc14": [[t0 + d * DAY, 0, 0.0] for d in range(100)],
        "skilled7": [[t0 + d * DAY, 0, 0.0] for d in range(100)],
        "trendcalm": [[t0 + d * DAY, 0, 0.0] for d in range(100)],
    }
    first = {k: t0 for k in curves}
    first["optskew"] = t0 + 80 * DAY
    info = vw.weights_at(t0 + 60 * DAY, curves, first)
    assert "optskew" not in info and len(info) == 7  # skew jeszcze nie gral
    assert info["stables7"]["w"] > info["taker24"]["w"]
    assert info["stables7"]["rAll"] == pytest.approx(29.5, abs=0.6)
    assert info["stables7"]["days"] == 60.0
    assert sum(v["w"] for v in info.values()) == pytest.approx(1.0)


def test_score_and_decide_with_hysteresis():
    w = {"a": 0.5, "b": 0.3, "c": 0.2}
    assert vw.score(w, {"a": "LONG", "b": "SHORT", "c": "HOLD"}) == pytest.approx(0.2)
    assert vw.score(w, {}) == 0.0
    assert vw.decide("HOLD", 0.2) == "LONG"
    assert vw.decide("LONG", -0.05) == "LONG"  # w pasmie -> bez zmiany
    assert vw.decide("LONG", -0.11) == "SHORT"
    assert vw.decide(None, 0.0) == "HOLD"


def test_weighted_vote_series_uses_day_weights_and_holds_none_signals():
    t0 = 1_790_000_000 - 1_790_000_000 % DAY
    candles = [{"ts": t0 + 40 * DAY + h * 3600, "price": 100.0} for h in range(48)]
    # "good" zarabia, "bad" traci - ich krzywe znane sprzed okna glosowania
    flat = [[t0 + d * DAY, 0, 0.0] for d in range(41)]
    curves = {
        "stables7": [[t0 + d * DAY, 0, d * 1.0] for d in range(41)],
        "taker24": [[t0 + d * DAY, 0, -d * 1.0] for d in range(41)],
        "trend14": flat, "hydra": flat, "optskew": flat, "btc14": flat,
    }
    sched = vw.WeightSchedule(curves, {k: t0 for k in curves})
    lists = {k: ["HOLD"] * 48 for k in curves}
    lists["stables7"] = ["LONG"] + [None] * 47
    lists["taker24"] = ["SHORT"] * 48
    out, scores = vw.weighted_vote_series(candles, lists, sched)
    # przy rownym glosowaniu remis (1 LONG, 1 SHORT); wazone: zarabiajaca
    # strategia przewaza, a None = trzyma swoje LONG
    assert out == ["LONG"] * 48
    assert all(s > 0.1 for s in scores)
    w = sched.weights_for(candles[0]["ts"])
    assert w["stables7"] == pytest.approx(vw.MAX_WEIGHT) and w["taker24"] == pytest.approx(vw.MIN_WEIGHT)


def test_first_signal_ts_skips_missing_data():
    candles = [{"ts": 10}, {"ts": 20}, {"ts": None}, {"ts": 40}]
    out = vw.first_signal_ts(candles, {"a": [None, "HOLD", "LONG", "LONG"], "b": [None, None, "LONG", None], "c": [None] * 4})
    assert out == {"a": 20.0}
