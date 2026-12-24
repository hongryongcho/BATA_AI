"""알고리즘 운용 — 매매법·시작일·시작 금액만 정하면 그날부터 매매법대로 굴린 결과와 다음 할 일을 계산한다 (화면 없는 계산부)

★ 이 파일은 웹(03_BATA_ALGO/dashboard/algo_run.py)과 백테스트 뷰어(app/bata/algo_run.py)에 '똑같은 파일'로 둔다.
  고칠 때는 한쪽을 고친 뒤 그대로 복사할 것. 다른 프로젝트 파일은 불러오지 않는다 (pandas·numpy 만 사용).

시작 방식 (중간에 시작해도 매매법에 올라탈 수 있게)
  ⑬ 바타매매법·⑱ 바타 플러스  2011년부터 이어 온 '지금 신호 상태'의 목표 비중을 시작일 종가에 그대로 산다
  ⑮ RSI rebalance             시작일 종가에 시작 금액의 50% 매수, 다음 거래일부터 RSI(14) 목표 비중
  ⑭ BATA_RSI(2)               현금으로 시작해 매수 신호를 기다린다 (시작일 종가가 신호면 바로 매수). QQQ 급락 쉼은 이어받는다
공통  종가 체결 · 1주 단위 · 수수료 편도 0.05% · 가격은 분할만 반영(배당은 현금 입금) · 양도세는 선택(다음 해 첫 거래일)
"""
from __future__ import annotations

import copy
import datetime as dt
import math
from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np
import pandas as pd

TICKERS = ["QQQ", "SOXX", "TQQQ", "SOXL", "GLD"]
MODEL_START = pd.Timestamp("2011-01-03")
FEE, TAX_RATE = 0.0005, 0.22


@dataclass(frozen=True)
class Algo:
    key: str
    no: str
    name: str
    lev: str
    ref: str
    assets: tuple
    desc: str

    @property
    def exact(self) -> bool:
        """표의 가격이 '이상·이하' 경계가 아니라 그 가격일 때의 예시인지 (매일 비율을 맞추는 매매법)"""
        return self.key.startswith("rebal")

    @property
    def label(self) -> str:
        return f"{self.no} {self.name} · {self.lev}"


ALGOS = {a.key: a for a in (
    Algo("bata_tqqq", "⑬", "바타매매법", "TQQQ", "QQQ", ("TQQQ", "GLD"),
         "QQQ 200일선 위에서는 TQQQ, 아래에서는 GLD. 과열이면 두 번에 나눠 팔고 달러로 보관해요."),
    Algo("rsi2_soxl", "⑭", "BATA_RSI(2)+F&G+QQQ가드", "SOXL", "QQQ", ("SOXL",),
         "SOXL 이 이틀 급락하면 전액 사고, 반등하면 전부 팔아요. 쉬는 동안은 현금이에요."),
    Algo("plus", "⑱", "바타 플러스", "TQQQ", "QQQ", ("TQQQ", "SOXL", "GLD"),
         "바타매매법에 12월 필터, 저점매수 SOXL, 변동성 조절을 더한 방식이에요."),
    Algo("rebal_soxl", "⑮", "RSI rebalance", "SOXL", "SOXL", ("SOXL",),
         "RSI(14)가 30 이하면 주식 100%, 40 이상이면 20%. 매일 종가에 비율만 맞춰요."),
    Algo("bata_soxl", "⑬", "바타매매법", "SOXL", "SOXX", ("SOXL", "GLD"),
         "SOXX 200일선 위에서는 SOXL, 아래에서는 GLD. 과열이면 한 번에 팔고 달러로 보관해요."),
    Algo("rebal_tqqq", "⑮", "RSI rebalance", "TQQQ", "TQQQ", ("TQQQ",),
         "RSI(14)가 30 이하면 주식 100%, 40 이상이면 20%. 매일 종가에 비율만 맞춰요."),
)}


# ══════════════════════════════ 미국 증시 달력 · 한국 시각 ══════════════════════════════
def _nth(y, m, wd, n):
    d = dt.date(y, m, 1)
    return d + dt.timedelta(days=(wd - d.weekday()) % 7 + 7 * (n - 1))


def _easter(y):
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    g = (b - (b + 8) // 25 + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    x = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * x) // 451
    return dt.date(y, (h + x - 7 * m + 114) // 31, (h + x - 7 * m + 114) % 31 + 1)


def _observed(d):
    return d + dt.timedelta(days={5: -1, 6: 1}.get(d.weekday(), 0))


@lru_cache(maxsize=64)
def holidays(y: int) -> frozenset:
    h = {_nth(y, 1, 0, 3), _nth(y, 2, 0, 3), _easter(y) - dt.timedelta(days=2),
         dt.date(y, 5, 31) - dt.timedelta(days=dt.date(y, 5, 31).weekday()), _nth(y, 9, 0, 1), _nth(y, 11, 3, 4),
         _observed(dt.date(y, 7, 4)), _observed(dt.date(y, 12, 25))}
    if y >= 2022:
        h.add(_observed(dt.date(y, 6, 19)))
    if dt.date(y, 1, 1).weekday() != 5:                 # 1/1 이 토요일이면 대체 휴장 없음
        h.add(_observed(dt.date(y, 1, 1)))
    return frozenset(h) | {dt.date(2012, 10, 29), dt.date(2012, 10, 30), dt.date(2018, 12, 5), dt.date(2025, 1, 9)}   # 규칙 밖 임시 휴장


def is_session(d: dt.date) -> bool:
    return d.weekday() < 5 and d not in holidays(d.year)


def is_half(d: dt.date) -> bool:
    if not is_session(d):
        return False
    return (d == _nth(d.year, 11, 3, 4) + dt.timedelta(days=1) or (d.month, d.day) == (12, 24)
            or ((d.month, d.day) == (7, 3) and dt.date(d.year, 7, 4).weekday() < 5))


def next_session(d: dt.date) -> dt.date:
    d += dt.timedelta(days=1)
    while not is_session(d):
        d += dt.timedelta(days=1)
    return d


def session_on_or_after(d: dt.date) -> dt.date:
    return d if is_session(d) else next_session(d)


def _dst(d: dt.date) -> bool:
    return _nth(d.year, 3, 6, 2) <= d < _nth(d.year, 11, 6, 1)


def _kst(d: dt.date, h: int, m: int) -> dt.datetime:
    """뉴욕 시각 → 한국 시각"""
    return dt.datetime(d.year, d.month, d.day, h, m) + dt.timedelta(hours=13 if _dst(d) else 14)


def close_kst(d: dt.date) -> dt.datetime:
    return _kst(d, 13 if is_half(d) else 16, 0)


def last_closed_session(now_utc: dt.datetime | None = None) -> dt.date:
    """마감이 끝난 가장 최근 거래일"""
    kst = (now_utc or dt.datetime.now(dt.timezone.utc)).replace(tzinfo=None) + dt.timedelta(hours=9)
    d = kst.date()
    while not (is_session(d) and close_kst(d) <= kst):
        d -= dt.timedelta(days=1)
    return d


def day_text(d) -> str:
    return f"{d.month}/{d.day:02d}({'월화수목금토일'[d.weekday()]})"


def session_text(d: dt.date) -> str:
    o, c = _kst(d, 9, 30), close_kst(d)
    return f"한국시간 {day_text(o)} {o:%H:%M} 개장 → {day_text(c)} {c:%H:%M} 마감" + (" · 조기 마감" if is_half(d) else "")


# ══════════════════════════════ 지표 (하루씩 이어 붙이는 방식) ══════════════════════════════
class Ref:
    """종가 한 줄: 이동평균·RSI(와일더)를 하루씩 갱신. ext() 는 원본을 바꾸지 않는다."""
    __slots__ = ("tail", "au", "ad", "n")

    def __init__(self, n: int, tail=(), au=None, ad=None):
        self.n, self.tail, self.au, self.ad = n, tail, au, ad

    def ext(self, px: float) -> "Ref":
        if not self.tail:
            return Ref(self.n, (px,))
        d = px - self.tail[-1]
        u, w = max(d, 0.0), max(-d, 0.0)
        a = 1 / self.n
        au = u if self.au is None else self.au + a * (u - self.au)
        ad = w if self.ad is None else self.ad + a * (w - self.ad)
        return Ref(self.n, self.tail[-259:] + (px,), au, ad)

    @property
    def last(self) -> float:
        return self.tail[-1]

    @property
    def rsi(self) -> float:
        if self.au is None:
            return float("nan")
        return 100.0 if self.ad == 0 else 100 - 100 / (1 + self.au / self.ad)

    def sma(self, k: int, back: int = 0) -> float:
        end = len(self.tail) - back
        return float("nan") if end < k else math.fsum(self.tail[end - k:end]) / k

    def price_at(self, target: float) -> float:
        """다음 종가가 얼마여야 RSI 가 target 이 되는지"""
        a = 1 / self.n
        au, ad, k = self.au * (1 - a), self.ad * (1 - a), target / (100 - target)
        return self.last + (k * ad - au) / a if au < k * ad else self.last - (au / k - ad) / a


# ══════════════════════════════ 신호 (계좌와 무관, 시장만 보고 결정) ══════════════════════════════
BATA_TH = {  # a_sell, a_rebuy, 분할, b_buy, b_exit, c_cross, c_exit
    "TQQQ": (80, 45, True, 35, 45, 55, 50),
    "SOXL": (75, 40, False, 30, 50, 50, 45),
}
STATE_KO = {"UP_HOLD": "상승기 · 전량 보유", "UP_HALF": "상승기 · 절반 보유 + 달러", "UP_CASH": "상승기 · 과열 매도 후 달러 대기",
            "SAFE_GLD": "안전기 · GLD", "SAFE_B": "안전기 · 저점매수", "SAFE_C": "안전기 · 조기진입"}


def bata_step(state, th, q: Ref, rsi_prev):
    a_sell, a_rebuy, split, b_buy, b_exit, c_cross, c_exit = th
    c, r, s100, s200 = q.last, q.rsi, q.sma(100), q.sma(200)
    if state.startswith("UP"):
        if c < s200:
            return "SAFE_GLD", "200일선 아래로 내려감"
        if r >= a_sell and state != "UP_CASH":
            if split and state == "UP_HOLD":
                return "UP_HALF", f"과열(RSI {a_sell} 이상) 1차 매도"
            return "UP_CASH", f"과열(RSI {a_sell} 이상) 매도"
        if r <= a_rebuy and state != "UP_HOLD":
            if split and state == "UP_CASH":
                return "UP_HALF", f"RSI {a_rebuy} 이하 1차 재매수"
            return "UP_HOLD", f"RSI {a_rebuy} 이하 재매수"
        return state, ""
    if c > s100:
        return "UP_HOLD", "100일선 위로 회복"
    if state == "SAFE_GLD":
        if r <= b_buy and s200 > q.sma(200, 20):
            return "SAFE_B", f"RSI {b_buy} 이하 저점매수"
        if rsi_prev < c_cross <= r:
            return "SAFE_C", f"RSI {c_cross} 위로 돌파, 조기진입"
    elif state == "SAFE_B" and r >= b_exit:
        return "SAFE_GLD", f"RSI {b_exit} 이상 반등 매도"
    elif state == "SAFE_C" and r < c_exit:
        return "SAFE_GLD", f"RSI {c_exit} 아래, 조기진입 종료"
    return state, ""


class BataModel:
    """⑬ — 상태가 바뀐 날만 목표 비중으로 맞춘다"""
    def __init__(self, lev, ref):
        self.lev, self.ref, self.th = lev, ref, BATA_TH[lev]
        self.q, self.state = Ref(14), "UP_HOLD"

    def step(self, date, row, fg):
        rp = self.q.rsi
        self.q = self.q.ext(row[self.ref])
        prev, why = self.state, ""
        if date >= MODEL_START:
            self.state, why = bata_step(self.state, self.th, self.q, rp)
        w = {"UP_HOLD": 1.0, "UP_HALF": 0.5, "SAFE_B": 1.0, "SAFE_C": 1.0}.get(self.state, 0.0)
        tgt = {self.lev: w, "GLD": 1.0 if self.state == "SAFE_GLD" else 0.0}
        return dict(w=tgt, force=self.state != prev, band=None, state=STATE_KO[self.state], why=why)


class PlusModel:
    """⑱ — ⑬ TQQQ 상태 + 12월 필터 + 저점매수·조기진입 SOXL + 변동성 목표 100%"""
    def __init__(self):
        self.b = BataModel("TQQQ", "QQQ")
        self.fix, self.ret, self.px, self.w = None, (), None, None

    def step(self, date, row, fg):
        self.b.step(date, row, fg)
        px, last = (row["TQQQ"], row["SOXL"]), self.px
        if date < MODEL_START:
            return dict(w={}, force=False, band=5.0, state="", why="")
        st = self.b.state
        w = {"UP_HOLD": (1., 0., 0.), "UP_HALF": (.5, 0., 0.), "UP_CASH": (0., 0., 0.), "SAFE_GLD": (0., 0., 1.)}.get(st, (0., 1., 0.))
        nx, dec = next_session(date.date()), False
        last_nov, last_dec = date.month == 11 and nx.month == 12, date.month == 12 and nx.month == 1
        if last_nov:
            self.fix = "TQQQ" if self.b.q.last > self.b.q.sma(200) else "GLD"
        if self.fix and not last_dec:
            w, dec = ((1., 0., 0.) if self.fix == "TQQQ" else (0., 0., 1.)), True
        if last_dec:
            self.fix = None
        lev, rv, k = w[0] + w[1], float("nan"), 1.0
        if last:
            rt, rs = px[0] / last[0] - 1, px[1] / last[1] - 1
            self.ret = self.ret[-19:] + ((w[0] * rt + w[1] * rs) / lev if lev > 0 else (rt + rs) / 2,)
        if len(self.ret) == 20:
            rv = float(np.std(self.ret, ddof=1) * math.sqrt(252))
            k = min(1.0, 1 / rv) if rv > 0 else 1.0
        self.px = px
        w = (w[0] * k, w[1] * k, w[2] + lev * (1 - k))
        force = self.w is None or max(abs(a - b) for a, b in zip(w, self.w)) > 0.01
        self.w = w
        tags = [f"12월 필터 ({self.fix} 고정)"] if dec else [STATE_KO[st]]
        if not dec and st in ("SAFE_B", "SAFE_C"):
            tags.append("SOXL 로 매수")
        if lev and k < 0.995:
            tags.append(f"변동성 조절 ×{k:.2f}")
        why = "12월 필터 시작" if last_nov else "12월 필터 종료" if last_dec else "비중 조정"
        return dict(w=dict(zip(("TQQQ", "SOXL", "GLD"), w)), force=force, band=5.0, state=" · ".join(tags), why=why)


def rebal_w(r: float) -> float:
    return 1.0 if r <= 30 else 0.2 if r >= 40 else 1.0 - 0.8 * (r - 30) / 10


class RebalModel:
    """⑮ — 매일 종가에 RSI(14) 목표 비중"""
    def __init__(self, lev):
        self.lev, self.q = lev, Ref(14)

    def step(self, date, row, fg):
        self.q = self.q.ext(row[self.lev])
        r = self.q.rsi
        w = rebal_w(r) if r == r else 0.2
        return dict(w={self.lev: w}, daily=True, state=f"RSI(14) {r:.1f} · 목표 주식 {w * 100:.0f}% · 달러 {100 - w * 100:.0f}%",
                    why=f"RSI {r:.0f} → 주식 {w * 100:.0f}%")


RSI2 = dict(buy=15.0, sell=90.0, greed=90, fear=25, crash=-0.05, rest=10, gc_days=12)


class Rsi2Model:
    """⑭ SOXL — 보유 여부에 따른 판단은 장부(Book)가 한다"""
    def __init__(self, lev):
        self.lev, self.s, self.q, self.rest, self.gc = lev, Ref(2), Ref(14), None, False

    def step(self, date, row, fg):
        prev = self.q.last if self.q.tail else None
        self.s, self.q = self.s.ext(row[self.lev]), self.q.ext(row["QQQ"])
        chg = row["QQQ"] / prev - 1 if prev else 0.0
        crash = chg <= RSI2["crash"]
        if crash:
            self.rest = date + pd.Timedelta(days=RSI2["rest"])
        gc = self.q.sma(50) > self.q.sma(200)
        new, self.gc = gc and not self.gc, gc
        fg = 50 if fg != fg else int(round(fg))
        return dict(rsi2=self.s.rsi, crash=crash, chg=chg, rest=self.rest, gc=gc, gc_new=new, fg=fg,
                    state=f"RSI(2) {self.s.rsi:.0f} · F&G {fg}", why="")


def make_model(a: Algo):
    if a.key.startswith("bata"):
        return BataModel(a.lev, a.ref)
    return PlusModel() if a.key == "plus" else RebalModel(a.lev) if a.key.startswith("rebal") else Rsi2Model(a.lev)


@dataclass
class Signals:
    algo: Algo
    index: pd.DatetimeIndex
    sig: list
    model: object
    fg_last: float


def build_signals(key: str, close: pd.DataFrame, fg: pd.Series | None = None) -> Signals:
    """시장 신호 전체 계산 — 시작일·금액과 무관하므로 매매법마다 한 번만 하면 된다"""
    a = ALGOS[key]
    cols = list(dict.fromkeys((a.ref, "QQQ") + a.assets))
    c = close[cols].dropna()
    c = c[c.index <= pd.Timestamp(close[cols].dropna().index[-1])]
    f = pd.Series(float("nan"), index=c.index)
    if fg is not None and len(fg):
        g = fg.dropna().sort_index()
        g = g[~g.index.duplicated(keep="last")]
        f = g.reindex(g.index.union(c.index)).ffill().reindex(c.index)
    m, out = make_model(a), []
    recs = c.to_dict("records")
    for d, row, v in zip(c.index, recs, f.to_numpy(dtype=float)):
        out.append(m.step(d, row, v))
    return Signals(a, c.index, out, m, float(f.iloc[-1]))


# ══════════════════════════════ 장부 ══════════════════════════════
@dataclass
class Order:
    side: str            # 매수 / 매도
    ticker: str
    qty: int
    price: float
    why: str = ""
    gain: float = 0.0


class Book:
    def __init__(self, capital: float, fee: float, tax: bool):
        self.cash, self.fee, self.tax = float(capital), fee, tax
        self.sh: dict[str, int] = {}
        self.basis: dict[str, float] = {}
        self.gains: dict[int, float] = {}
        self.year = None
        self.gc_until, self.gc_used, self.gc_new = None, False, False

    def value(self, px) -> float:
        return self.cash + sum(q * px[t] for t, q in self.sh.items())

    def _buy(self, t, q, px, why):
        q = min(int(q), int(max(self.cash, 0) // (px * (1 + self.fee)) if px > 0 else 0))
        if q <= 0:
            return []
        cost = q * px * (1 + self.fee)
        self.cash -= cost
        self.sh[t] = self.sh.get(t, 0) + q
        self.basis[t] = self.basis.get(t, 0.0) + cost
        return [Order("매수", t, q, px, why)]

    def _sell(self, t, q, px, why):
        have = self.sh.get(t, 0)
        q = min(int(q), have)
        if q <= 0:
            return []
        got, b = q * px * (1 - self.fee), self.basis[t] * q / have
        self.cash += got
        self.gains[self.year] = self.gains.get(self.year, 0.0) + got - b
        self.basis[t] -= b
        self.sh[t] = have - q
        if not self.sh[t]:
            del self.sh[t], self.basis[t]
        return [Order("매도", t, q, px, why, got - b)]

    def _to(self, target: dict, px, why):
        """목표 수량으로: 줄일 것 먼저 팔고, 그다음 현금 안에서 산다"""
        out = []
        for t in list(self.sh):
            out += self._sell(t, self.sh[t] - target.get(t, 0), px[t], why)
        for t, q in target.items():
            out += self._buy(t, q - self.sh.get(t, 0), px[t], why)
        return out

    def new_year(self, date, px):
        """새해 첫 거래일: 세금 옵션이 켜져 있으면 작년 실현이익의 22%"""
        prev, self.year = self.year, date.year
        if prev is None or prev == date.year or not self.tax or self.gains.get(prev, 0) <= 0:
            return 0.0, []
        due, out = self.gains[prev] * TAX_RATE, []
        hv = self.value(px) - self.cash
        if self.cash < due and hv > 0:
            f = min(1.0, (due - self.cash) / (hv * (1 - self.fee)))
            for t in list(self.sh):
                out += self._sell(t, math.ceil(self.sh[t] * f), px[t], "양도세 낼 돈 마련")
        self.cash -= due
        return due, out

    def trade(self, a: Algo, date, px, s: dict, first: bool) -> list[Order]:
        if a.key.startswith("rsi2"):
            return self._rsi2(a.lev, date, px[a.lev], s)
        eq = self.value(px)
        if s.get("daily"):
            t, p = a.lev, px[a.lev]
            if first:
                return self._buy(t, eq * 0.5 // (p * (1 + self.fee)), p, "시작: 50% 매수")
            return self._to({t: math.floor(s["w"][t] * eq / p + 1e-9)}, px, s["why"])
        w = {t: s["w"].get(t, 0.0) for t in a.assets}
        far = s["band"] is not None and max(abs(self.sh.get(t, 0) * px[t] / eq - w[t]) for t in w) > s["band"] / 100
        if not (first or s["force"] or far):
            return []
        return self._to({t: math.floor(max(eq, 0) * v / (px[t] * (1 + self.fee)) + 1e-9) for t, v in w.items()}, px,
                        "시작: 지금 신호 비중으로 매수" if first else s["why"] or "비중 조정")

    def _rsi2(self, t, date, p, s):
        held = self.sh.get(t, 0)
        if held:
            self.gc_new = self.gc_new or s["gc_new"]
            why = ""
            if s["crash"]:
                why = f"QQQ {s['chg'] * 100:.1f}% 급락 → 강제 매도"
            elif self.gc_until is not None and date < self.gc_until:
                return []
            elif s["rsi2"] >= RSI2["sell"]:
                after_wait, self.gc_until = self.gc_until is not None, None
                if after_wait:
                    why = "골든크로스 지연이 끝나 매도"
                elif s["fg"] <= RSI2["fear"]:
                    return []
                elif s["gc"] and self.gc_new and not self.gc_used:
                    self.gc_until, self.gc_used = date + pd.Timedelta(days=RSI2["gc_days"]), True
                    return []
                else:
                    why = f"RSI(2) {s['rsi2']:.0f} 매도"
            else:
                self.gc_until = None
            if not why:
                return []
            self.gc_until, self.gc_used, self.gc_new = None, False, False
            return self._sell(t, held, p, why)
        if s["rsi2"] <= RSI2["buy"] and s["fg"] < RSI2["greed"] and not (s["rest"] is not None and date <= s["rest"]):
            self.gc_until, self.gc_used, self.gc_new = None, False, False
            return self._buy(t, self.cash // (p * (1 + self.fee)), p, f"RSI(2) {s['rsi2']:.0f} 매수")
        return []


# ══════════════════════════════ 운용 결과 ══════════════════════════════
@dataclass
class Line:
    side: str            # up / down / ""
    text: str
    price: float = float("nan")
    chg: float = float("nan")
    ref: str = ""        # "QQQ $500.00" 처럼 함께 볼 기준 가격
    orders: list = field(default_factory=list)


@dataclass
class Plan:
    date: dt.date
    when: str
    orders: list         # 지금 가격 그대로 마감할 때의 주문
    state: str
    lines: list
    notes: list


@dataclass
class Run:
    algo: Algo
    start: dt.date               # 실제 시작 거래일
    capital: float
    started: bool
    last_date: dt.date           # 계산에 쓴 마지막 종가 날짜
    hist: pd.DataFrame           # 날짜별 equity·cash·종목별 평가액·hold(같은 돈으로 그냥 보유)
    trades: list                 # dict(date, side, ticker, qty, price, amount, gain, why)
    shares: dict
    avg: dict
    px: dict
    cash: float
    equity: float
    ret: float
    day_ret: float
    mdd: float
    hold_ret: float
    realized_year: float
    tax_paid: float
    state: str
    today: list                  # 마지막 종가일에 나온 주문
    plans: list


def _beta(close, a, b) -> float:
    r = close[[a, b]].pct_change().tail(60).dropna()
    return float(np.clip(r[a].cov(r[b]) / r[b].var(), 1.0, 5.0)) if len(r) > 20 else 3.0


def orders_text(orders) -> str:
    return ", ".join(f"{o.ticker} {o.qty:,}주 {o.side}" for o in orders) or "매매 없음"


def _simulate_day(a, model, book, date, row, fg, first):
    m, b = copy.copy(model), copy.deepcopy(book)
    if isinstance(m, PlusModel):
        m.b = copy.copy(m.b)
    s = m.step(date, row, fg)
    b.new_year(date, row)
    return m, b, s, b.trade(a, date, row, s, first)


def _plan(a, model, book, date: dt.date, row0: dict, fg, first: bool, beta: float):
    """하루 계획: 지금 가격 그대로일 때 + 종가가 달라질 때"""
    ts = pd.Timestamp(date)

    def at(m: float):
        row = dict(row0)
        if a.ref == a.lev or a.key.startswith("rsi2"):
            row[a.lev] = row0[a.lev] * (1 + m)
        else:
            row[a.ref] = row0[a.ref] * (1 + m)
            row[a.lev] = row0[a.lev] * max(1 + 3 * m, 0.01)
            if a.key == "plus":
                row["SOXL"] = row0["SOXL"] * max(1 + beta * m, 0.01)
        return (row,) + _simulate_day(a, model, book, ts, row, fg, first)

    row, m1, b1, s0, flat = at(0.0)
    lines, notes, P = [], [], row0[a.lev]

    def ln(m, text=None):
        r, _, _, s, od = at(m)
        x = r[a.lev]
        ref = f"{a.ref} ${r[a.ref]:,.2f}" if a.ref != a.lev and not a.key.startswith("rsi2") else ""
        return Line("up" if m > 0 else "down", text or s["why"] or s["state"], x, x / P - 1, ref, od)

    if a.key.startswith("rebal"):
        if first:
            notes.append("첫날은 RSI와 상관없이 시작 금액의 50%만 사고, 다음 거래일부터 목표 비중에 맞춰요.")
        else:
            q = model.q
            pts = {0.10: None, 0.05: None, -0.05: None, -0.10: None}
            for k in (40, 35, 30):
                x = q.price_at(k) / P - 1
                if 0.002 < abs(x) <= 0.5 and all(abs(x - y) > 0.004 for y in pts):
                    pts[x] = k
            lines = [ln(m) for m in sorted(pts, reverse=True)]
            notes.append("종가 직전 가격이 표와 다르면 가까운 줄을 기준으로 수량을 맞추세요.")
    elif a.key.startswith("rsi2"):
        have = book.sh.get(a.lev, 0)
        if have:
            x = model.s.price_at(RSI2["sell"])
            wait = book.gc_until is not None and ts < book.gc_until
            if not wait:
                lines.append(Line("up" if x >= P else "down", f"RSI(2) {RSI2['sell']:g} 이상이면 전량 매도", x, x / P - 1, "",
                                  [Order("매도", a.lev, have, x)]))
            else:
                notes.append(f"골든크로스로 매도를 미루는 중이에요 ({day_text(book.gc_until)}까지).")
            if s0["fg"] <= RSI2["fear"]:
                notes.append(f"F&G {s0['fg']} — {RSI2['fear']} 이하라 RSI 매도는 보류돼요.")
            notes.append("QQQ가 하루 5% 이상 떨어져 마감하면 가격과 상관없이 전량 매도예요.")
        else:
            rest = model.rest is not None and ts <= model.rest
            x = model.s.price_at(RSI2["buy"])
            if rest:
                notes.append(f"QQQ 급락 뒤 쉬는 기간이에요. {day_text(model.rest)}까지 매수하지 않아요.")
            elif s0["fg"] >= RSI2["greed"]:
                notes.append(f"F&G {s0['fg']} — {RSI2['greed']} 이상이라 매수를 보류해요.")
            elif x > 0:
                n = int(max(book.cash, 0) // (x * (1 + book.fee)))
                lines.append(Line("up" if x >= P else "down", f"RSI(2) {RSI2['buy']:g} 이하면 전액 매수", x, x / P - 1, "",
                                  [Order("매수", a.lev, n, x)]))
                notes.append("QQQ가 하루 5% 이상 급락하는 날은 매수하지 않아요. 마감 전에 QQQ를 확인하고 주문을 취소하세요.")
    else:
        def key(r):
            _, _, _, s, od = r
            return tuple(s["w"].get(t, 0.0) for t in a.assets), tuple((o.side, o.ticker) for o in od)

        def same(x, y):
            return x[1] == y[1] and max(abs(i - j) for i, j in zip(x[0], y[0])) <= 0.05
        for sign in (1, -1):
            last, n = key(at(0.0)), 0
            for i in range(1, 41):
                m = sign * i * 0.0025
                if same(key(at(m)), last):
                    continue
                lo, hi = m - sign * 0.0025, m
                for _ in range(10):
                    mid = (lo + hi) / 2
                    lo, hi = (mid, hi) if same(key(at(mid)), last) else (lo, mid)
                lines.append(ln(hi))
                last, n = key(at(m)), n + 1
                if n >= 3:
                    break
        lines.sort(key=lambda l: -l.price)
        lines.sort(key=lambda l: l.side != "up")
        if not lines:
            notes.append(f"{a.ref}가 하루 ±10% 안에서 움직이면 신호가 바뀌지 않아요.")
        else:
            notes.append(f"판단 기준은 {a.ref} 종가예요. {a.lev} 가격은 {a.ref} 변동의 3배로 계산한 근사치예요.")
    return Plan(date, session_text(date), flat, s0["state"], lines, notes), m1, b1, row


def start_run(sg: Signals, close: pd.DataFrame, div: pd.DataFrame | None, start, capital: float,
              fee: float = FEE, tax: bool = False) -> Run:
    a = sg.algo
    s_day = session_on_or_after(max(pd.Timestamp(start), MODEL_START).date())
    cols = list(dict.fromkeys((a.ref, "QQQ") + a.assets))
    c = close[cols].reindex(sg.index)
    book = Book(capital, fee, tax)
    dates = sg.index[sg.index >= pd.Timestamp(s_day)]
    off = len(sg.index) - len(dates)
    rows, trades, tax_paid, today = [], [], 0.0, []
    recs = c.iloc[off:].to_dict("records")
    dv = None if div is None else div.reindex(columns=cols).reindex(dates).fillna(0.0).to_dict("records")
    for i, (d, px) in enumerate(zip(dates, recs)):
        due, od = book.new_year(d, px)
        if due:
            tax_paid += due
            trades.append(dict(date=d, side="세금", ticker="-", qty=0, price=0.0, amount=due, gain=0.0, why="작년 실현이익의 22%"))
        if dv:
            for t, q in book.sh.items():
                if dv[i][t]:
                    book.cash += q * dv[i][t]
                    trades.append(dict(date=d, side="배당", ticker=t, qty=q, price=dv[i][t], amount=q * dv[i][t], gain=0.0, why="배당 입금"))
        today = od + book.trade(a, d, px, sg.sig[off + i], i == 0)
        trades += [dict(date=d, side=o.side, ticker=o.ticker, qty=o.qty, price=o.price, amount=o.qty * o.price, gain=o.gain, why=o.why)
                   for o in today]
        rows.append(dict(equity=book.value(px), cash=book.cash, hold=capital * px[a.lev] / recs[0][a.lev],
                         **{t: book.sh.get(t, 0) * px[t] for t in a.assets}))
    hist = pd.DataFrame(rows, index=dates, columns=["equity", "cash", "hold", *a.assets])
    px = {t: float(v) for t, v in c.iloc[-1].items()}
    if len(hist):
        e = hist["equity"]
        eq = float(e.iloc[-1])
        prev = float(e.iloc[-2]) if len(e) > 1 else capital
        mdd = float((e / np.maximum(e.cummax(), capital) - 1).min())
        hold = float(hist["hold"].iloc[-1] / capital - 1)
    else:
        eq, prev, mdd, hold = float(capital), float(capital), 0.0, 0.0
    run = Run(a, s_day, float(capital), bool(len(hist)), sg.index[-1].date(), hist, trades, dict(book.sh),
              {t: book.basis[t] / q for t, q in book.sh.items()}, px, book.cash, eq, eq / capital - 1, eq / prev - 1, mdd, hold,
              book.gains.get(sg.index[-1].year, 0.0), tax_paid, sg.sig[-1]["state"], today, [])
    beta = _beta(close, "SOXL", "QQQ") if a.key == "plus" else 3.0
    d1 = max(next_session(run.last_date), s_day)
    p1, m1, b1, r1 = _plan(a, sg.model, book, d1, px, sg.fg_last, not run.started, beta)
    d2 = next_session(d1)
    p2, *_ = _plan(a, m1, b1, d2, r1, sg.fg_last, False, beta)
    run.plans = [p1, p2]
    return run


def todo(run: Run) -> list[str]:
    """다음 장에 할 일 — 두 화면이 같은 문장을 쓴다"""
    p, a, out = run.plans[0], run.algo, []
    c = close_kst(p.date)
    chk = c - dt.timedelta(minutes=10)
    if not run.started:
        out.append(f"개장 전까지 계좌에 ${run.capital:,.0f}를 준비하세요.")
    if a.key.startswith("rsi2") and p.lines and not any(n.startswith("F&G") for n in p.notes):
        x = p.lines[0]
        side = x.orders[0].side
        out.append(f"{a.lev} ${x.price:,.2f}에 '종가 지정가(LOC)' {side} {x.orders[0].qty:,}주 주문을 걸어 두세요. "
                   f"종가가 이 가격 {'이하' if side == '매수' else '이상'}일 때만 {'사요' if side == '매수' else '팔아요'}.")
    elif p.orders:
        out.append(f"지금 가격 기준 주문은 {orders_text(p.orders)}예요. 종가에 체결되는 주문(LOC·MOC)으로 넣으세요.")
    elif not run.started:
        out.append("지금 가격 그대로면 첫날에는 사지 않고 현금으로 기다려요.")
    else:
        out.append("지금 가격 그대로면 매매 없이 그대로 보유해요.")
    if p.lines and not a.key.startswith("rsi2"):
        out.append(f"마감 10분 전({day_text(chk)} {chk:%H:%M})에 가격을 확인하고, 아래 표의 가격에 닿았으면 그 줄의 매매로 바꾸세요.")
    elif p.orders and not a.key.startswith("rsi2"):
        out.append(f"수량은 마감 10분 전({day_text(chk)} {chk:%H:%M}) 가격으로 한 번 더 맞추면 정확해요.")
    return out


def stale_text(last: dt.date, now_utc=None) -> str:
    want = last_closed_session(now_utc)
    return "" if last >= want else f"시세가 {day_text(last)} 종가까지예요. {day_text(want)} 종가가 들어오면 다시 계산돼요."
