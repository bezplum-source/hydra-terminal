"""Powtorka wyscigu "od poczatku" - wspolna dla strony (build_site) i dla
pipeline'u (wagi glosowania wazonego).

Sygnaly kazdej strategii sa liczone od nowa z cen i z pol zapisanych na
swiecach, tymi samymi funkcjami co w pipeline, wiec zmiana reguly (np. pasmo
+-1% w trendzie od 14.12.2026) obejmuje cala historie Hydry, a nie tylko
swiece od dnia zmiany ("licz od poczatku istnienia hydry. ZAWSZE - wszystko").
"""

from __future__ import annotations

from hydra_signals import strategies as strat
from hydra_signals import vote_weights as vw
from live import market as mkt
from live import options as opt
from live import perp_flow as pf
from live import stables as stb

# zrodla glownego sygnalu, przy ktorych sygnal portfeli jest w `signalHydra`
_HYDRA_IN_FIELD = ("trend14", "trend_wallets", "vote", "wvote")


def pullback_series(trend: list[str], candles: list[dict]) -> list[str]:
    """Sygnaly strategii "Trend + wejscie z portfeli" po kolei (zalezy od
    wlasnej pozycji). Swieca z bledna cena nie zmienia pozycji - tak jak w
    samym wyscigu, ktory ja pomija."""
    out: list[str] = []
    pos = strat.HOLD
    for t, c, ok in zip(trend, candles, strat.price_flags(candles)):
        if ok:
            pos = strat.pullback_signal(pos, t, c.get("composite"))
        out.append(pos)
    return out


def _btc_signals(sub: list[dict], market_history: dict | None) -> list[str | None]:
    """Trend BTC na kazdej swiecy - z historii cen BTC (z pasmem), a dla swiec
    spoza jej zasiegu z pola zapisanego na swiecy."""
    lookups = mkt.build_lookups(market_history) if market_history else None
    out: list[str | None] = []
    for c in sub:
        if lookups is not None and c.get("ts") is not None:
            f = mkt.features_at(lookups, c["ts"])
            out.append(f["btcSignal"] if f["btcPrice"] is not None else c.get("btcSignal"))
        else:
            out.append(c.get("btcSignal"))
    return out


def _skew_signals(sub: list[dict], options_history: dict | None) -> list[str | None]:
    """Skew opcji wzgledem mediany z 30 dni (od 14.12.2026), liczony od nowa
    dla calej historii. Mediana z migawek Deribit, a gdy ich brak - z wartosci
    skew zapisanych na swiecach."""
    if options_history and options_history.get("snapshots"):
        snaps = sorted(options_history["snapshots"], key=lambda s: s["t"])
        times = [s["t"] / 1000.0 for s in snaps]
        skews = [s.get("skew") for s in snaps]
    else:
        pts = [(c["ts"], c.get("optSkew")) for c in sub if c.get("ts") is not None and c.get("optSkew") is not None]
        times = [float(t) for t, _ in pts]
        skews = [v for _, v in pts]
    return [
        opt.skew_signal(c.get("optSkew"), opt.skew_median(times, skews, c.get("ts")) if c.get("ts") is not None else None)
        for c in sub
    ]


def lookback_lists(
    candles_history: list[dict], market_history: dict | None = None, options_history: dict | None = None
) -> tuple[list[dict], dict[str, list]]:
    """(swiece od pierwszej ze znacznikiem czasu, {strategia: sygnaly}) - bez
    glosowan. Pusta para, gdy nie ma czego liczyc."""
    hist = [c for c in candles_history if c.get("price")]
    if not hist:
        return [], {}
    start_i = next((i for i, c in enumerate(hist) if c.get("ts") is not None), None)
    if start_i is None:
        return [], {}
    trend_all = strat.trend_series(hist)  # z pasmem +-1% (strat.TREND_BAND_PCT)
    sub = hist[start_i:]
    trend = trend_all[start_i:]
    hydra_sigs = [
        c.get("signalHydra", c.get("signal", "HOLD")) if c.get("signalSource") in _HYDRA_IN_FIELD else c.get("signal", "HOLD")
        for c in sub
    ]
    btc = _btc_signals(sub, market_history)
    lists = {
        "trend14": trend,
        # przed przelaczeniem `signal` BYL sygnalem portfeli; po przelaczeniu
        # ten sam sygnal jest w `signalHydra`
        "hydra": hydra_sigs,
        "eth": [strat.LONG] * len(sub),
        # Etap 2: trend BTC (brak danych = None = bez zmiany pozycji)
        "btc14": btc,
        "ethbtc14": [mkt.combined_signal(t, b) for t, b in zip(trend, btc)],
        "pullback": pullback_series(trend, sub),
        # Etap 5: tylko tam, gdzie bufor transakcji ma dane (None = brak gry)
        "skilled7": [c.get("signalSkilled") for c in sub],
        "antiweak7": [c.get("signalVsUnskilled") for c in sub],
        # Etap 4: agresorzy (zasieg bufora Hyperliquid) i trend + OI (od 14.11)
        "taker24": [c.get("signalTaker") for c in sub],
        "trendoi": [pf.trend_oi_signal(t, c.get("oiChange24h")) for t, c in zip(trend, sub)],
        # Etap 6: stablecoiny (DefiLlama - historia od poczatku Hydry)
        "stables7": [c.get("signalStables") for c in sub],
        "trendstables": [stb.trend_stables_signal(t, c.get("stablesChange7dUsd")) for t, c in zip(trend, sub)],
        # Etap 7: DVOL z historia od poczatku; skew opcji dopiero od 14.11
        "trendcalm": [opt.trend_calm_signal(t, c.get("dvol"), c.get("dvolSma14")) for t, c in zip(trend, sub)],
        "optskew": _skew_signals(sub, options_history),
    }
    return sub, lists


def voter_lists(lists: dict[str, list]) -> dict[str, list]:
    return {k: v for k, v in lists.items() if k not in strat.VOTE_EXCLUDED}


def weight_schedule(sub: list[dict], lists: dict[str, list], voters_race: dict | None = None) -> vw.WeightSchedule:
    """Harmonogram wag z krzywych kapitalu strategii w powtorce "od poczatku".
    `voters_race` - gotowa powtorka (zeby nie liczyc jej drugi raz)."""
    voters = voter_lists(lists)
    race = voters_race if voters_race is not None else strat.replay_race(sub, voters)
    curves = {k: race["strategies"][k]["curve"] for k in voters if k in race["strategies"]}
    return vw.WeightSchedule(curves, vw.first_signal_ts(sub, voters))


def full_replay(sub: list[dict], lists: dict[str, list]) -> tuple[dict, vw.WeightSchedule, list[float | None]]:
    """Powtorka wszystkich strategii + oba glosowania. Zwraca (wyscig,
    harmonogram wag, wyniki glosowania wazonego na kazdej swiecy)."""
    race = strat.replay_race(sub, lists)
    schedule = weight_schedule(sub, lists, race)
    voters = voter_lists(lists)
    wvote, scores = vw.weighted_vote_series(sub, voters, schedule)
    votes = strat.replay_race(sub, {"wvote": wvote, "vote": strat.vote_series(lists)})
    race["strategies"] = {**votes["strategies"], **race["strategies"]}
    return race, schedule, scores
