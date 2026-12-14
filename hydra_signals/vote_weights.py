"""Glosowanie wazone - glowny sygnal Hydry od 14.12.2026.

Decyzja Jakuba (14.12.2026): kazda strategia z wyscigu glosuje dalej, ale jej
glos wazy tyle, ile zarobila - od poczatku Hydry i w ostatnich 30 dniach.
Zaden pojedynczy wskaznik ani jedna rodzina wskaznikow nie moze przejac
glownego sygnalu. Zwykle glosowanie (kazdy glos = 1) zostaje w wyscigu jako
punkt odniesienia ("Glosowanie rowne").

Regula (ustalona z gory, nie dopasowywana do historii):

    waga surowa = exp( wynik_od_poczatku * dojrzalosc / 25  +  wynik_30_dni / 10 )

  * wynik_od_poczatku - wynik strategii w powtorce "od poczatku" w %, liczony
    tylko z danych znanych do danego momentu (point-in-time);
  * dojrzalosc = min(1, dni_gry / 90) - mloda strategia nie dostaje duzej
    wagi za kilka szczesliwych tygodni;
  * wynik_30_dni - zmiana kapitalu strategii w ostatnich 30 dniach (od jej
    startu, jesli gra krocej) - "jakie ostatnie ruchy wykonywala".

Wagi sa normalizowane do 100% i ograniczane jednoczesnie:
  * jedna strategia: najwyzej 20%, najmniej 2%;
  * jedna rodzina danych (np. wszystkie strategie z trendem): najwyzej 40%.

Wagi liczone sa raz na dobe (o polnocy UTC) z danych sprzed tej chwili.

Wynik glosowania = suma(waga * kierunek) / suma(wag), kierunek LONG = +1,
SHORT = -1, poza rynkiem = 0. Wynik od -1 do +1. Powyzej +0,10 -> LONG,
ponizej -0,10 -> SHORT, pomiedzy -> bez zmiany (histereza, mniej przypadkowych
zmian pozycji przy remisie).
"""

from __future__ import annotations

import math
from typing import Iterable

LONG, SHORT, HOLD = "LONG", "SHORT", "HOLD"
_DIR = {LONG: 1.0, SHORT: -1.0, HOLD: 0.0}

DAY_S = 86400

# Rodziny danych - strategie korzystajace z tego samego zrodla informacji
# glosuja w duzej mierze tak samo, wiec razem nie moga miec wiecej niz 40%.
FAMILIES = {
    "trend14": "trend",
    "btc14": "trend",
    "ethbtc14": "trend",
    "pullback": "trend",
    "trendoi": "trend",
    "trendcalm": "trend",
    "stables7": "stable",
    "trendstables": "stable",
    "hydra": "portfele",
    "skilled7": "portfele",
    "antiweak7": "portfele",
    "taker24": "kontrakty",
    "optskew": "opcje",
}
FAMILY_NAMES = {
    "trend": "trend",
    "stable": "stablecoiny",
    "portfele": "portfele",
    "kontrakty": "kontrakty (Hyperliquid)",
    "opcje": "opcje (Deribit)",
}

MAX_WEIGHT = 0.20
MIN_WEIGHT = 0.02
FAMILY_MAX = 0.40
TEMP_ALL = 25.0
TEMP_RECENT = 10.0
MATURITY_DAYS = 90.0
RECENT_DAYS = 30.0
THRESHOLD = 0.10


def family_of(name: str) -> str:
    return FAMILIES.get(name, name)


def raw_weight(r_all: float, days: float, r_recent: float) -> float:
    maturity = max(0.0, min(1.0, days / MATURITY_DAYS))
    x = r_all * maturity / TEMP_ALL + r_recent / TEMP_RECENT
    return math.exp(max(-50.0, min(50.0, x)))


def _feasible_family_cap(fams: dict[str, list[str]], cap: float, fam_cap: float) -> float:
    """Gdy gra za malo rodzin, zeby 40% na rodzine dalo razem 100% (np. na
    poczatku historii, gdy dane maja tylko strategie trendu), limit rodziny
    jest podnoszony do najmniejszej wartosci, przy ktorej wagi da sie ulozyc."""

    def total(fc: float) -> float:
        return sum(min(fc, len(m) * cap) for m in fams.values())

    if total(fam_cap) >= 1.0 - 1e-12:
        return fam_cap
    lo, hi = fam_cap, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if total(mid) >= 1.0:
            hi = mid
        else:
            lo = mid
    return hi


def apply_limits(
    raw: dict[str, float],
    *,
    cap: float = MAX_WEIGHT,
    floor: float = MIN_WEIGHT,
    fam_cap: float = FAMILY_MAX,
    families: dict[str, str] | None = None,
) -> dict[str, float]:
    """Normalizuje wagi do sumy 1 i jednoczesnie pilnuje limitow: kazda waga
    w [floor, cap], suma wag jednej rodziny <= fam_cap.

    Waga = clip(lambda * s_rodziny * waga_surowa, floor, cap): jeden wspolny
    mnoznik lambda (dobrany tak, zeby suma byla 1) i mnoznik rodziny s <= 1
    (mniejszy od 1 tylko dla rodziny, ktora inaczej przekroczylaby limit).
    Proporcje miedzy strategiami, ktorych limity nie dotycza, zostaja
    zachowane, a strategia podniesiona do minimum nie "rosnie" dalej."""
    keys = [k for k, v in raw.items() if v is not None and v > 0]
    n = len(keys)
    if n == 0:
        return {}
    fam = families or FAMILIES
    floor = min(floor, 1.0 / n)
    cap = max(cap, 1.0 / n)
    fams: dict[str, list[str]] = {}
    for k in keys:
        fams.setdefault(fam.get(k, k), []).append(k)
    fc = _feasible_family_cap(fams, cap, fam_cap)
    floor = min(floor, min(fc / len(m) for m in fams.values()))
    total_raw = sum(raw[k] for k in keys)
    r = {k: raw[k] / total_raw for k in keys}

    def clip(x: float) -> float:
        return min(max(x, floor), cap)

    def fam_sum(mem: list[str], scale: float) -> float:
        return sum(clip(scale * r[k]) for k in mem)

    def fam_scale(mem: list[str], lam: float) -> float:
        if fam_sum(mem, lam) <= fc:
            return lam
        # suma rosnie z mnoznikiem; przy mnozniku ~0 = len * floor <= fc
        lo, hi = -80.0, math.log(lam)
        for _ in range(100):
            mid = (lo + hi) / 2
            if fam_sum(mem, math.exp(mid)) > fc:
                hi = mid
            else:
                lo = mid
        return math.exp(lo)

    def total(lam: float) -> float:
        return sum(fam_sum(mem, fam_scale(mem, lam)) for mem in fams.values())

    lo, hi = -60.0, 60.0  # log(lambda)
    for _ in range(120):
        mid = (lo + hi) / 2
        if total(math.exp(mid)) > 1.0:
            hi = mid
        else:
            lo = mid
    lam = math.exp((lo + hi) / 2)
    w: dict[str, float] = {}
    for mem in fams.values():
        sc = fam_scale(mem, lam)
        for k in mem:
            w[k] = clip(sc * r[k])
    s = sum(w.values())
    return {k: w[k] / s for k in keys}


def result_at(curve: list, t: float) -> float:
    """Wynik strategii (w %) na ostatnim punkcie krzywej kapitalu z czasem <= t.
    `curve` to lista punktow [ts, ..., wynik%] (jak w ksiedze wyscigu)."""
    lo, hi = 0, len(curve)
    while lo < hi:  # pierwsza pozycja z ts > t (krzywa rosnaco po czasie)
        mid = (lo + hi) // 2
        if curve[mid][0] <= t:
            lo = mid + 1
        else:
            hi = mid
    return float(curve[lo - 1][-1]) if lo > 0 else 0.0


def relative_change(now_pct: float, then_pct: float) -> float:
    """Zmiana kapitalu miedzy dwoma punktami krzywej, w % (nie roznica punktow)."""
    return ((1.0 + now_pct / 100.0) / (1.0 + then_pct / 100.0) - 1.0) * 100.0


def weights_at(t: float, curves: dict[str, list], first_ts: dict[str, float]) -> dict[str, dict]:
    """Wagi na chwile `t` (unix s) z krzywych kapitalu znanych do tej chwili.
    Strategia, ktora jeszcze nie grala (brak danych przed `t`), nie glosuje.
    Zwraca {strategia: {"w", "raw", "rAll", "r30", "days", "family"}}."""
    info: dict[str, dict] = {}
    for k, curve in curves.items():
        f = first_ts.get(k)
        if f is None or f >= t:
            continue
        days = (t - f) / DAY_S
        r_all = result_at(curve, t)
        r_then = result_at(curve, max(f, t - RECENT_DAYS * DAY_S))
        r30 = relative_change(r_all, r_then)
        info[k] = {
            "raw": raw_weight(r_all, days, r30),
            "rAll": round(r_all, 2),
            "r30": round(r30, 2),
            "days": round(days, 1),
            "family": family_of(k),
        }
    w = apply_limits({k: v["raw"] for k, v in info.items()})
    for k, v in info.items():
        v["w"] = w.get(k, 0.0)
    return info


def score(weights: dict[str, float], positions: dict[str, str | None]) -> float:
    """Wazony wynik glosowania w [-1, 1]."""
    tot = sum(weights.values())
    if tot <= 0:
        return 0.0
    return sum(w * _DIR.get(positions.get(k) or HOLD, 0.0) for k, w in weights.items()) / tot


def decide(prev: str | None, sc: float, threshold: float = THRESHOLD) -> str:
    if sc > threshold:
        return LONG
    if sc < -threshold:
        return SHORT
    return prev if prev in (LONG, SHORT) else HOLD


def first_signal_ts(candles: list[dict], signal_lists: dict[str, list]) -> dict[str, float]:
    """Czas pierwszej swiecy, na ktorej strategia miala sygnal (start gry)."""
    out: dict[str, float] = {}
    for k, sigs in signal_lists.items():
        for s, c in zip(sigs, candles):
            if s is not None and c.get("ts") is not None:
                out[k] = float(c["ts"])
                break
    return out


def day_start(ts: float) -> int:
    return int(ts // DAY_S) * DAY_S


class WeightSchedule:
    """Wagi na kazda dobe UTC z krzywych "od poczatku" (liczone leniwie)."""

    def __init__(self, curves: dict[str, list], first_ts: dict[str, float]):
        self.curves = {k: [p for p in c if p[0] is not None] for k, c in curves.items()}
        self.first_ts = first_ts
        self._cache: dict[int, dict[str, dict]] = {}

    def info_for(self, ts: float) -> dict[str, dict]:
        d = day_start(ts)
        if d not in self._cache:
            self._cache[d] = weights_at(d, self.curves, self.first_ts)
        return self._cache[d]

    def weights_for(self, ts: float) -> dict[str, float]:
        return {k: v["w"] for k, v in self.info_for(ts).items()}


def weighted_vote_series(
    candles: list[dict], signal_lists: dict[str, list], schedule: WeightSchedule, voters: Iterable[str] | None = None
) -> tuple[list[str], list[float | None]]:
    """Glosowanie wazone po kolei (widok "od poczatku"). Sygnal None = strategia
    zostaje przy dotychczasowym stanowisku (jak w wyscigu)."""
    keys = list(voters) if voters is not None else list(signal_lists)
    last: dict[str, str] = {}
    pos = HOLD
    out: list[str] = []
    scores: list[float | None] = []
    for i, c in enumerate(candles):
        for k in keys:
            s = signal_lists[k][i]
            if s in _DIR:
                last[k] = s
        ts = c.get("ts")
        if ts is None:
            out.append(pos)
            scores.append(None)
            continue
        sc = score(schedule.weights_for(ts), last)
        pos = decide(pos, sc)
        out.append(pos)
        scores.append(round(sc, 4))
    return out, scores
