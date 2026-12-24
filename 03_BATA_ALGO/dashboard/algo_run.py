"""알고리즘 운용 — 매매법·시작일·시작 금액만 정하면 그날부터 매매법대로 굴린 결과와 다음 할 일을 계산한다 (화면 없는 계산부)

★ 이 파일은 웹(03_BATA_ALGO/dashboard/algo_run.py)과 백테스트 뷰어(app/bata/algo_run.py)에 '똑같은 파일'로 둔다.
  고칠 때는 한쪽을 고친 뒤 그대로 복사할 것. 다른 프로젝트 파일은 불러오지 않는다 (pandas·numpy 만 사용).

시작 방식 (중간에 시작해도 매매법에 올라탈 수 있게)
  신호형   ⑬ ⑯ ⑰ ⑱ ⑨ ⑩ ⑧   2011년부터 이어 온 '지금 신호 상태'의 비중을 시작일 종가에 그대로 산다
  새로 시작 ① ② ③ ⑤ ⑦ ⑪      그날부터 1회차로 새로 시작한다
  ⑮ RSI rebalance             시작일 종가에 시작 금액의 50% 매수, 다음 거래일부터 RSI(14) 목표 비중
  ⑭ BATA_RSI(2)               현금으로 시작해 매수 신호를 기다린다 (시작일 종가가 신호면 바로 매수). QQQ 급락 쉼은 이어받는다
종료  종료일 종가에 전량 매도하고, 아직 내지 않은 양도세(실현이익의 22%)를 모두 뺀 세후 금액으로 수익률을 확정한다.
      종료일이 아직 오지 않았으면 그날까지 계속 운용하고, 그날 할 일을 '전량 매도'로 안내한다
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

TICKERS = ["QQQ", "SOXX", "TQQQ", "SOXL", "GLD", "BIL", "IEF", "SCHD"]
MODEL_START = pd.Timestamp("2011-01-03")
FEE, TAX_RATE = 0.0005, 0.22


@dataclass(frozen=True)
class Algo:
    key: str
    kind: str            # 계산 방식 (같은 매매법이면 종목이 달라도 같음)
    no: str
    name: str
    lev: str             # 대표 종목 (표의 가격)
    ref: str             # 신호를 판단하는 종목. lev 와 같으면 그 종목 가격만 보고 판단
    assets: tuple
    desc: str

    @property
    def exact(self) -> bool:
        """표의 가격이 '이상·이하' 경계가 아니라 그 가격일 때의 예시인지 (매일 비율을 맞추는 매매법)"""
        return self.kind == "rebal"

    @property
    def method(self) -> str:
        return f"{self.no} {self.name}"

    @property
    def label(self) -> str:
        return f"{self.no} {self.name} · {'TQQQ+SOXL' if self.kind in ('dual', 'rot10') else self.lev}"


def _algos():
    X = {"TQQQ": "QQQ", "SOXL": "SOXX"}
    out = []

    def add(kind, no, name, desc, levs=("TQQQ", "SOXL"), own=False, extra=(), keys=None):
        for i, t in enumerate(levs):
            out.append(Algo(keys[i] if keys else f"{kind}_{t.lower()}", kind, no, name, t, t if own else X.get(t, "QQQ"),
                            tuple(dict.fromkeys((t,) + tuple(extra))), desc))
    add("bata", "⑬", "바타매매법", "기준 지수(QQQ·SOXX)가 200일선 위면 레버리지, 아래면 GLD. 과열이면 팔고 달러로 보관해요. TQQQ는 두 번에 나눠 팔아요.", extra=("GLD",))
    add("rsi2", "⑭", "BATA_RSI(2)+F&G+QQQ가드", "이틀 급락하면 전액 사고, 반등하면 전부 팔아요. 쉬는 동안은 현금이에요. TQQQ는 15% 수익이면 바로 팔아요.", ("SOXL", "TQQQ"))
    add("plus", "⑱", "바타 플러스", "바타매매법에 12월 필터, 저점매수 SOXL, 변동성 조절을 더한 방식이에요.", ("TQQQ",), extra=("SOXL", "GLD"), keys=("plus",))
    add("rebal", "⑮", "RSI rebalance", "RSI(14)가 30 이하면 주식 100%, 40 이상이면 20%. 매일 종가에 비율만 맞춰요.", ("SOXL", "TQQQ"), own=True)
    add("hybrid", "⑯", "바타↔RSI 교차", "바타매매법으로 가다가 레버리지를 다 팔면 RSI rebalance로 넘기고, 반등하면 바타로 돌아와요.")
    add("rot10", "⑰", "TQQQ·SOXL RSI 로테이션", "QQQ RSI가 낮으면 SOXL, 높으면 TQQQ 비중을 늘려요. 하락장에는 GLD로 피하고 변동성이 크면 줄여요.", ("TQQQ",),
        extra=("SOXL", "GLD", "BIL"), keys=("rot10",))
    add("infinite", "⑪", "무한매수법 V3.0", "시작 금액을 20번에 나눠 매일 사고, 평단보다 오르면 나눠 팔아요.", own=True)
    add("scale", "③", "분할매수·분할매도", "시작가에서 10%씩 내릴 때마다 5번에 나눠 사고, 평단에서 10%씩 오를 때마다 나눠 팔아요.", own=True)
    add("trend", "⑨", "추세추종·이동평균", "기준 지수가 200일선 위면 레버리지, 아래면 단기채(BIL)를 들고 있어요.", extra=("BIL",))
    add("meanrev", "⑩", "평균회귀 (RSI·볼린저)", "기준 지수가 과매도면 레버리지를 사고, 과매수면 팔아 단기채(BIL)로 옮겨요.", extra=("BIL",))
    add("dual", "⑧", "듀얼 모멘텀", "매달 마지막 거래일에 1년 수익률이 더 좋은 쪽(TQQQ·SOXL)을 골라요. 둘 다 약하면 중기채(IEF)예요.", ("TQQQ",),
        extra=("SOXL", "IEF", "BIL"), keys=("dual",))
    add("buyhold", "①", "바이앤홀드", "첫날 전액 사서 계속 들고 있어요.", own=True)
    add("dca", "②", "적립식 투자", "시작 금액을 24번으로 나눠 매달 첫 거래일에 사요.", own=True)
    add("schd", "⑤", "리밸런싱 (SCHD 50:50)", "레버리지와 SCHD를 반반 들고, 분기마다 또는 10%p 넘게 벌어지면 다시 맞춰요.", own=True, extra=("SCHD",))
    add("divgrow", "⑦", "배당성장 (SCHD)", "SCHD를 전액 사요. SCHD를 고르면 배당으로 SCHD를 더 사고, TQQQ·SOXL을 고르면 배당으로 그 종목을 사요.",
        ("SCHD", "TQQQ", "SOXL"), own=True, extra=("SCHD",))
    return {a.key: a for a in out}


ALGOS = _algos()


def methods() -> dict:
    """화면용: 매매법 → 고를 수 있는 종목별 항목"""
    m: dict[str, list[Algo]] = {}
    for a in ALGOS.values():
        m.setdefault(a.method, []).append(a)
    return m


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


def session_on_or_before(d: dt.date) -> dt.date:
    while not is_session(d):
        d -= dt.timedelta(days=1)
    return d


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

    def boll(self, k: int = 20, w: float = 2.0) -> tuple:
        if len(self.tail) < k:
            return float("nan"), float("nan")
        x = np.array(self.tail[-k:]); m, s = float(x.mean()), float(x.std(ddof=1))
        return m - w * s, m + w * s

    def mom(self, k: int = 252) -> float:
        return self.tail[-1] / self.tail[-1 - k] - 1 if len(self.tail) > k else float("nan")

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


RSI2 = {"SOXL": dict(buy=15.0, sell=90.0, target=0.0), "TQQQ": dict(buy=15.0, sell=75.0, target=15.0)}
GREED, FEAR, CRASH, REST_DAYS, GC_DAYS = 90, 25, -0.05, 10, 12


class Rsi2Model:
    """⑭ — 보유 여부에 따른 판단은 장부(Book)가 한다"""
    def __init__(self, lev):
        self.lev, self.s, self.q, self.rest, self.gc = lev, Ref(2), Ref(14), None, False

    def step(self, date, row, fg):
        prev = self.q.last if self.q.tail else None
        self.s, self.q = self.s.ext(row[self.lev]), self.q.ext(row["QQQ"])
        chg = row["QQQ"] / prev - 1 if prev else 0.0
        crash = chg <= CRASH
        if crash:
            self.rest = date + pd.Timedelta(days=REST_DAYS)
        gc = self.q.sma(50) > self.q.sma(200)
        new, self.gc = gc and not self.gc, gc
        fg = 50 if fg != fg else int(round(fg))
        return dict(rsi2=self.s.rsi, crash=crash, chg=chg, rest=self.rest, gc=gc, gc_new=new, fg=fg,
                    state=f"RSI(2) {self.s.rsi:.0f} · F&G {fg}", why="")


class TrendModel:
    """⑨ — 기준 지수 200일선 위 레버리지 / 아래 BIL"""
    def __init__(self, lev, ref):
        self.lev, self.ref, self.q, self.up = lev, ref, Ref(14), None

    def step(self, date, row, fg):
        self.q = self.q.ext(row[self.ref])
        up = self.q.last > self.q.sma(200)
        ch, self.up = up != self.up, up
        return dict(w={self.lev if up else "BIL": 1.0}, force=ch, band=None, state=f"{self.ref} 200일선 {'위' if up else '아래'}",
                    why=(f"{self.ref} 200일선 {'위로 올라감' if up else '아래로 내려감'}" if ch else ""))


class MeanRevModel:
    """⑩ — RSI(14) 30·70 또는 볼린저밴드(20, 2σ) 이탈"""
    def __init__(self, lev, ref):
        self.lev, self.ref, self.q, self.on = lev, ref, Ref(14), None

    def step(self, date, row, fg):
        self.q = self.q.ext(row[self.ref])
        if date < MODEL_START:
            return dict(w={}, force=False, band=None, state="", why="")
        c, r, (lo, hi), why, prev = self.q.last, self.q.rsi, self.q.boll(), "", self.on
        if self.on is None:
            self.on = False
        elif not self.on and (r < 30 or c < lo):
            self.on, why = True, "과매도 매수 (RSI 30 아래 또는 볼린저 하단)"
        elif self.on and (r > 70 or c >= hi):
            self.on, why = False, "과매수 매도 (RSI 70 위 또는 볼린저 상단)"
        return dict(w={self.lev if self.on else "BIL": 1.0}, force=self.on != prev, band=None,
                    state=f"{self.ref} RSI {r:.0f} · {'과매수까지 보유' if self.on else '과매도 대기 (BIL)'}", why=why)


class DualModel:
    """⑧ — 매달 마지막 거래일에 QQQ·SOXX 12개월 수익률 비교"""
    def __init__(self):
        self.r, self.cur = {t: Ref(14) for t in ("QQQ", "SOXX", "BIL")}, None

    def step(self, date, row, fg):
        self.r = {t: x.ext(row[t]) for t, x in self.r.items()}
        why, prev = "", self.cur
        if date >= MODEL_START and (self.cur is None or next_session(date.date()).month != date.month):
            q, x, b = (self.r[t].mom() for t in ("QQQ", "SOXX", "BIL"))
            best, bm = ("TQQQ", q) if q >= x else ("SOXL", x)
            self.cur = best if bm > b else "IEF"
            why = f"1년 수익률 QQQ {q * 100:+.0f}% · SOXX {x * 100:+.0f}% → {self.cur}"
        q, x = self.r["QQQ"].mom(), self.r["SOXX"].mom()
        return dict(w={self.cur: 1.0} if self.cur else {}, force=self.cur != prev, band=None,
                    state=f"{self.cur} 보유 · 1년 수익률 QQQ {q * 100:+.0f}% · SOXX {x * 100:+.0f}%", why=why if self.cur != prev else "")


class HybridModel:
    """⑯ — ⑬ 로 가다가 현금화하면 ⑮(④ 빠른 매도), 레버리지 RSI 가 X 이상 & 바타 보유 신호면 ⑬ 으로"""
    BACK = {"TQQQ": 50.0, "SOXL": 65.0}

    def __init__(self, lev, ref):
        self.lev, self.b, self.q = lev, BataModel(lev, ref), Ref(14)
        self.rsi_mode, self.f, self.fast = False, 1.0, False

    def step(self, date, row, fg):
        self.b = copy.copy(self.b)
        s = self.b.step(date, row, fg)
        self.q = self.q.ext(row[self.lev])
        x = self.q.rsi
        self.fast = True if x <= 30 else False if x >= 55 else self.fast
        if date < MODEL_START:
            return dict(w={}, force=False, band=None, state="", why="")
        f, prev, why, force = s["w"][self.lev], self.f, s["why"], False
        if not self.rsi_mode:
            if f <= 0:
                self.rsi_mode, why = True, f"{s['why'] or '바타 현금화'} → RSI rebalance로 전환"
            else:
                force = f != prev
        elif x >= self.BACK[self.lev] and f > 0:
            self.rsi_mode, force, why = False, True, f"RSI {x:.0f} · 바타 보유 신호 → 바타매매법으로 복귀"
        else:
            why = ""
        self.f = f
        if not self.rsi_mode:
            return dict(w={self.lev: f}, force=force, band=None, state=f"바타 구간 · {s['state']}", why=why)
        hi = 35.0 if self.fast else 40.0
        w = 1.0 if x <= 30 else 0.2 if x >= hi else 1.0 - 0.8 * (x - 30) / (hi - 30)
        return dict(w={self.lev: w}, daily=True, state=f"RSI 구간 · RSI(14) {x:.1f} · 목표 주식 {w * 100:.0f}%",
                    why=why or f"RSI {x:.0f} → 주식 {w * 100:.0f}%")


class Rot10Model:
    """⑰ — QQQ RSI 비율 + 종목별 대피 + 저점매수 + 과열 덜기 + 변동성 목표 60%"""
    def __init__(self):
        self.q, self.x, self.px, self.ret = Ref(14), Ref(14), None, ()
        self.onq = self.onx = True
        self.dip = self.trim = False

    @staticmethod
    def _regime(on, r):
        return not r.last < r.sma(200) if on else r.last > r.sma(100)

    def step(self, date, row, fg):
        self.q, self.x = self.q.ext(row["QQQ"]), self.x.ext(row["SOXX"])
        if date < MODEL_START:
            return dict(w={}, force=False, band=5.0, state="", why="")
        self.onq, self.onx = self._regime(self.onq, self.q), self._regime(self.onx, self.x)
        r = self.q.rsi
        t = min(1.0, max(0.0, (r - 30) / 50))
        a, b, g, c = t if self.onq else 0.0, 1 - t if self.onx else 0.0, 0.0, 0.0
        if not self.onq:
            if r <= 35 and self.q.sma(200) > self.q.sma(200, 20):
                self.dip = True
            if r >= 45:
                self.dip = False
            if self.dip:
                a, b = t, 1 - t
        self.trim = True if r >= 80 else False if r <= 45 else self.trim
        if self.trim and self.onq:
            a, b = a / 2, b / 2
            c = 1 - a - b
        px = (row["TQQQ"], row["SOXL"])
        if self.px:
            self.ret = self.ret[-19:] + ((px[0] / self.px[0] + px[1] / self.px[1]) / 2 - 1,)
        self.px, k = px, 1.0
        if len(self.ret) == 20:
            rv = float(np.std(self.ret, ddof=1) * math.sqrt(252))
            k = min(1.0, 0.6 / rv) if rv > 0 else 1.0
            g += (a + b) * (1 - k)
            a, b = a * k, b * k
        g += max(0.0, 1 - a - b - g - c)
        w = dict(TQQQ=a, SOXL=b, GLD=g, BIL=c)
        tags = [f"QQQ RSI {r:.0f}"] + ["QQQ 대피"] * (not self.onq) + ["SOXX 대피"] * (not self.onx) \
            + ["저점매수"] * (self.dip and not self.onq) + ["과열 덜기"] * (self.trim and self.onq) + [f"변동성 조절 ×{k:.2f}"] * (k < 0.995)
        return dict(w=w, force=False, band=5.0, state=" · ".join(tags), why="비중 조정 (목표와 5%p 넘게 벌어짐)")


class PlainModel:
    """①②③⑤⑦⑪ — 시장 신호 없이 장부가 스스로 판단. 새 달인지만 알려 준다"""
    def __init__(self):
        self.month = None

    def step(self, date, row, fg):
        new, self.month = self.month != date.month, date.month
        return dict(new_month=new, state="", why="")


def make_model(a: Algo):
    two = dict(bata=BataModel, trend=TrendModel, meanrev=MeanRevModel, hybrid=HybridModel)
    if a.kind in two:
        return two[a.kind](a.lev, a.ref)
    one = dict(rebal=RebalModel, rsi2=Rsi2Model)
    if a.kind in one:
        return one[a.kind](a.lev)
    return dict(plus=PlusModel, dual=DualModel, rot10=Rot10Model).get(a.kind, PlainModel)()


@dataclass
class Signals:
    algo: Algo
    index: pd.DatetimeIndex
    sig: list
    model: object
    fg_last: float


def _cols(a: Algo) -> list[str]:
    return list(dict.fromkeys((a.ref, "QQQ") + (("SOXX",) if a.kind in ("dual", "rot10") else ()) + a.assets))


def build_signals(key: str, close: pd.DataFrame, fg: pd.Series | None = None) -> Signals:
    """시장 신호 전체 계산 — 시작일·금액과 무관하므로 매매법마다 한 번만 하면 된다"""
    a = ALGOS[key]
    cols = _cols(a)
    # 신호에 쓰는 종목은 레버리지 ETF 상장 전부터 읽어 이동평균·12개월 수익률이 2011년 첫날부터 맞게 나오도록 한다
    need = ["QQQ", a.ref] + {"dual": ["SOXX", "BIL"], "rot10": ["SOXX"]}.get(a.kind, []) \
        + (list(a.assets) if a.ref == a.lev or a.kind in ("rsi2", "hybrid") else [])
    c = close[cols].dropna(subset=list(dict.fromkeys(need)))
    c = c[(c.index < MODEL_START) | c.notna().all(axis=1)]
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
        self.entry = 0.0                 # ⑭ 매수가 (수익 목표용)
        self.v: dict = {}                # 새로 시작하는 매매법의 진행 상태 (회차·평단 기준 등)
        self.note = ""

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

    def unpaid_tax(self) -> float:
        """지금 끝낼 때 낼 양도세 — 세금 옵션이 켜져 있으면 지난해까지는 이미 냈으므로 올해분만"""
        return sum(max(g, 0.0) for y, g in self.gains.items() if not self.tax or y == self.year) * TAX_RATE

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
        own = getattr(self, f"_{a.kind}", None)
        if own:
            return own(a, date, px, s, first)
        eq = self.value(px)
        if s.get("daily"):
            t, p = a.lev, px[a.lev]
            if first and a.kind == "rebal":
                return self._buy(t, eq * 0.5 // (p * (1 + self.fee)), p, "시작: 50% 매수")
            for k in [k for k in self.sh if k != t]:            # ⑯ 바타에서 넘어온 GLD 정리
                pre = self._sell(k, self.sh[k], px[k], s["why"])
                return pre + self._to({t: math.floor(s["w"][t] * self.value(px) / p + 1e-9)}, px, s["why"])
            return self._to({t: math.floor(s["w"][t] * eq / p + 1e-9)}, px, "시작: 지금 신호 비중으로 매수" if first else s["why"])
        w = {t: s["w"].get(t, 0.0) for t in a.assets}
        far = s["band"] is not None and max(abs(self.sh.get(t, 0) * px[t] / eq - w[t]) for t in w) > s["band"] / 100
        if not (first or s["force"] or far):
            return []
        if a.kind == "rot10":                      # 백테스트 엔진과 같은 수량 계산 (목표 금액과의 차이만큼)
            out, why = [], "시작: 지금 신호 비중으로 매수" if first else s["why"]
            for t in a.assets:
                d = self.sh.get(t, 0) * px[t] - w[t] * eq
                if d > 1:
                    out += self._sell(t, round(d / px[t]), px[t], why)
            for t in a.assets:
                d = w[t] * eq - self.sh.get(t, 0) * px[t]
                if d > 1:
                    out += self._amt(t, d, px[t], why)
            return out
        return self._to({t: math.floor(max(eq, 0) * v / (px[t] * (1 + self.fee)) + 1e-9) for t, v in w.items()}, px,
                        "시작: 지금 신호 비중으로 매수" if first else s["why"] or "비중 조정")

    def _all(self, t, p, why):
        return self._buy(t, max(self.cash, 0) // (p * (1 + self.fee)), p, why)

    def _amt(self, t, usd, p, why):
        return self._buy(t, max(min(usd, self.cash), 0) // (p * (1 + self.fee)), p, why)

    # ---- ⑭
    def _rsi2(self, a, date, px, s, first):
        t, p, R = a.lev, px[a.lev], RSI2[a.lev]
        held = self.sh.get(t, 0)
        if held:
            self.gc_new = self.gc_new or s["gc_new"]
            why = ""
            if s["crash"]:
                why = f"QQQ {s['chg'] * 100:.1f}% 급락 → 강제 매도"
            elif self.gc_until is not None and date < self.gc_until:
                return []
            else:
                over = s["rsi2"] >= R["sell"]
                if self.gc_until is not None and over:
                    why = "골든크로스 지연이 끝나 매도"
                self.gc_until = None
                if not why and R["target"] and p >= self.entry * (1 + R["target"] / 100):
                    why = f"수익 목표 {R['target']:g}% 달성"
                if not why and over:
                    if s["fg"] <= FEAR:
                        return []
                    if s["gc"] and self.gc_new and not self.gc_used:
                        self.gc_until, self.gc_used = date + pd.Timedelta(days=GC_DAYS), True
                        return []
                    why = f"RSI(2) {s['rsi2']:.0f} 매도"
            if not why:
                return []
            self.gc_until, self.gc_used, self.gc_new = None, False, False
            return self._sell(t, held, p, why)
        if s["rsi2"] <= R["buy"] and s["fg"] < GREED and not (s["rest"] is not None and date <= s["rest"]):
            self.gc_until, self.gc_used, self.gc_new, self.entry = None, False, False, p
            return self._all(t, p, f"RSI(2) {s['rsi2']:.0f} 매수")
        return []

    # ---- ① ② ⑤ ⑦
    def _buyhold(self, a, date, px, s, first):
        p = px[a.lev]
        self.note = "계속 보유"
        return self._all(a.lev, p, "시작: 전액 매수" if first else "배당 재투자") if first or self.cash > p * 1.01 else []

    def _dca(self, a, date, px, s, first):
        v, p, out = self.v, px[a.lev], []
        if first:
            v.update(n=0, unit=self.cash / 24)
        if v["n"] < 24 and (v["n"] == 0 or s["new_month"]):
            v["n"] += 1
            out = self._amt(a.lev, self.cash if v["n"] == 24 else v["unit"], p, f"적립 {v['n']}/24회")
        elif v["n"] >= 24 and self.cash > p * 1.01:
            out = self._all(a.lev, p, "남은 현금·배당 재투자")
        self.note = f"적립 {v['n']}/24회 완료"
        return out

    def _schd(self, a, date, px, s, first):
        eq, t = self.value(px), a.lev
        cur = self.sh.get(t, 0) * px[t] / eq
        why = ("시작: 반반 매수" if first else "분기 정기 리밸런싱" if s["new_month"] and date.month in (1, 4, 7, 10)
               else "10%p 넘게 벌어져 다시 맞춤" if abs(cur - 0.5) > 0.10 else "")
        out = self._to({k: math.floor(eq * 0.5 / (px[k] * (1 + self.fee)) + 1e-9) for k in (t, "SCHD")}, px, why) if why else []
        self.note = " · ".join(f"{k} {self.sh.get(k, 0) * px[k] / self.value(px) * 100:.0f}%" for k in (t, "SCHD"))
        return out

    def _divgrow(self, a, date, px, s, first):
        self.note = f"SCHD 보유 · 배당은 {a.lev} 매수"
        return self._all("SCHD", px["SCHD"], "시작: SCHD 전액 매수") if first else self._all(a.lev, px[a.lev], f"배당으로 {a.lev} 매수")

    # ---- ③
    def _scale(self, a, date, px, s, first):
        v, t, c, out = self.v, a.lev, px[a.lev], []
        if v.get("p0") is None:
            v.update(p0=c, budget=self.cash / 5, bought=0, sold=0)
        while v["sold"] == 0 and v["bought"] < 5 and c <= v["p0"] * (1 - 0.1 * v["bought"]):
            v["bought"] += 1
            out += self._amt(t, v["budget"], c, f"분할매수 {v['bought']}차")
        avg = self.basis[t] / self.sh[t] if self.sh.get(t) else 0
        while avg and v["sold"] < 5 and self.sh.get(t) and c >= avg * (1 + 0.1 * (v["sold"] + 1)):
            left, v["sold"] = 5 - v["sold"], v["sold"] + 1
            out += self._sell(t, self.sh[t] if left == 1 else math.ceil(self.sh[t] / left), c, f"분할매도 {v['sold']}차")
        self.note = f"분할매수 {v['bought']}/5 · 분할매도 {v['sold']}/5"
        if not self.sh.get(t) and v["sold"] > 0:
            v["p0"], self.note = None, "모두 매도 · 다음 거래일에 새로 시작"
        return out

    # ---- ⑪ V3.0
    def _infinite(self, a, date, px, s, first):
        v, t, c, out = self.v, a.lev, px[a.lev], []
        star0, step, tp0 = (15.0, 1.5, 0.15) if t == "TQQQ" else (20.0, 2.0, 0.20)
        if first:
            v.update(unit=self.cash / 20, inv=0.0, gain=0.0)

        def spent(od):
            return sum(o.qty * o.price * (1 + self.fee) for o in od)

        def T():
            return math.ceil(v["inv"] / v["unit"] * 100 - 1e-9) / 100
        q = self.sh.get(t, 0)
        if not q:
            out = self._amt(t, v["unit"], c, "새 사이클 첫 매수")
            v.update(inv=spent(out), gain=0.0)
            self.note = f"T {T():.2f} / 20"
            return out
        avg, n = self.basis[t] / q, T()
        star, tp = avg * (1 + (star0 - step * n) / 100), avg * (1 + tp0)
        if n > 19:
            out = self._sell(t, q // 4 if q >= 4 else q, c, "원금 소진 → 1/4 매도")
            v["inv"] *= self.sh.get(t, 0) / q
            if c >= tp and self.sh.get(t):
                out += self._sell(t, self.sh[t], c, f"평단 +{tp0 * 100:.0f}% 매도")
        else:
            if c >= star and q // 4:
                out = self._sell(t, q // 4, c, "별지점 1/4 매도")
                v["inv"] *= self.sh.get(t, 0) / q
            if c >= tp and self.sh.get(t):
                out += self._sell(t, self.sh[t], c, f"평단 +{tp0 * 100:.0f}% 매도")
            if not out:
                if n < 10:
                    if c <= star - 0.01:
                        out += self._amt(t, v["unit"] / 2, c, "별지점 매수 (절반)")
                    if c <= avg:
                        out += self._amt(t, v["unit"] / 2, c, "평단 매수 (절반)")
                elif c <= star - 0.01:
                    out += self._amt(t, v["unit"], c, "별지점 매수 (1회분)")
                v["inv"] += spent(out)
        v["gain"] += sum(o.gain for o in out)
        self.note = f"T {T():.2f} / 20 · 평단 ${avg:,.2f}"
        if not self.sh.get(t):
            v.update(unit=v["unit"] + max(0.0, v["gain"]) / 40, inv=0.0)
            self.note = "사이클 종료 · 다음 거래일에 새로 시작"
        return out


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
    closing: bool = False    # 종료일 (전량 매도)


@dataclass
class Run:
    algo: Algo
    start: dt.date               # 실제 시작 거래일
    capital: float
    started: bool
    last_date: dt.date           # 계산에 쓴 마지막 종가 날짜 (종료했으면 종료일)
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
    plans: list                  # 다음 장, 그다음 장. 종료일 뒤는 없음 (종료했으면 빈 목록)
    data_date: dt.date = None    # 시세의 마지막 날짜
    end: dt.date | None = None   # 실제 종료 거래일 (정하지 않았으면 None)
    ended: bool = False          # 종료일 종가까지 나와 수익률이 확정됨. equity·ret·hold_ret 은 세후
    gross: float = 0.0           # 종료 정산 세금을 빼기 전 금액
    end_tax: float = 0.0         # 종료할 때 뺀 양도세

    @property
    def result(self) -> str:
        """종료 결과: 익절 / 손절 / 본전 (세후 기준)"""
        return "익절" if self.ret > 5e-5 else "손절" if self.ret < -5e-5 else "본전"

    @property
    def status(self) -> str:
        if self.ended:
            return f"{self.result} 종료"
        if self.end:
            return f"{day_text(self.end)} 종료 예정"
        return "운용 중" if self.started else "시작 전"


def _beta(close, a, b) -> float:
    r = close[[a, b]].pct_change().tail(60).dropna()
    return float(np.clip(r[a].cov(r[b]) / r[b].var(), 1.0, 5.0)) if len(r) > 20 else 3.0


def orders_text(orders) -> str:
    return ", ".join(f"{o.ticker} {o.qty:,}주 {o.side}" for o in orders) or "매매 없음"


def _merge(orders) -> list:
    """같은 날 같은 종목 주문은 합쳐서 안내"""
    m: dict = {}
    for o in orders:
        k = (o.side, o.ticker)
        if k in m:
            m[k].qty += o.qty
            m[k].why += f" + {o.why}"
        else:
            m[k] = copy.copy(o)
    return list(m.values())


def _simulate_day(a, model, book, date, row, fg, first):
    m, b = copy.copy(model), copy.deepcopy(book)
    if isinstance(m, PlusModel):
        m.b = copy.copy(m.b)
    s = m.step(date, row, fg)
    b.new_year(date, row)
    return m, b, s, _merge(b.trade(a, date, row, s, first))


def _rsi2_plan(a, model, book, ts, s0, P, lines, notes):
    R, have = RSI2[a.lev], book.sh.get(a.lev, 0)

    def add(x, text, side, n):
        lines.append(Line("up" if x >= P else "down", text, x, x / P - 1, "", [Order(side, a.lev, n, x)]))
    if have:
        if book.gc_until is not None and ts < book.gc_until:
            notes.append(f"골든크로스로 매도를 미루는 중이에요 ({day_text(book.gc_until)}까지).")
        else:
            x = model.s.price_at(R["sell"])
            y = book.entry * (1 + R["target"] / 100) if R["target"] else float("inf")
            if s0["fg"] <= FEAR:
                notes.append(f"F&G {s0['fg']} — {FEAR} 이하라 RSI 매도는 보류돼요.")
            if y <= x or (s0["fg"] <= FEAR and y < float("inf")):
                add(y, f"수익 목표 {R['target']:g}%면 전량 매도", "매도", have)
            elif s0["fg"] > FEAR:
                add(x, f"RSI(2) {R['sell']:g} 이상이면 전량 매도", "매도", have)
        notes.append("QQQ가 하루 5% 이상 떨어져 마감하면 가격과 상관없이 전량 매도예요.")
    elif model.rest is not None and ts <= model.rest:
        notes.append(f"QQQ 급락 뒤 쉬는 기간이에요. {day_text(model.rest)}까지 매수하지 않아요.")
    elif s0["fg"] >= GREED:
        notes.append(f"F&G {s0['fg']} — {GREED} 이상이라 매수를 보류해요.")
    else:
        x = model.s.price_at(R["buy"])
        if x > 0:
            add(x, f"RSI(2) {R['buy']:g} 이하면 전액 매수", "매수", int(max(book.cash, 0) // (x * (1 + book.fee))))
            notes.append("QQQ가 하루 5% 이상 급락하는 날은 매수하지 않아요. 마감 전에 QQQ를 확인하고 주문을 취소하세요.")


def _month_note(a, book, date) -> str:
    """정해진 날에만 움직이는 매매법의 다음 날짜"""
    d = date
    if a.kind == "dual":
        while next_session(d).month == d.month:
            d = next_session(d)
        return ("이날이 한 달에 한 번 판단하는 날이에요. QQQ와 SOXX가 서로 다르게 움직이면 결과가 달라질 수 있어요." if d == date
                else f"매달 마지막 거래일에만 판단해요. 다음 판단일은 {day_text(d)}이에요.")
    d = next_session(date)
    while not (d.month != date.month and (a.kind != "schd" or d.month in (1, 4, 7, 10))):
        d = next_session(d)
    if a.kind == "schd":
        return f"다음 정기 리밸런싱은 {day_text(d)}이에요. 그 전에도 비중이 10%p 넘게 벌어지면 맞춰요."
    return f"다음 적립일은 {day_text(d)}이에요." if a.kind == "dca" and book.v.get("n", 0) < 24 else ""


def _plan(a, model, book, date: dt.date, row0: dict, fg, first: bool, beta: float):
    """하루 계획: 지금 가격 그대로일 때 + 종가가 달라질 때"""
    ts, own = pd.Timestamp(date), a.ref == a.lev

    def at(m: float):
        row = dict(row0)
        if own:
            row[a.lev] = row0[a.lev] * (1 + m)
        else:
            row[a.ref] = row0[a.ref] * (1 + m)
            row[a.lev] = row0[a.lev] * max(1 + 3 * m, 0.01)
            if a.kind == "plus":
                row["SOXL"] = row0["SOXL"] * max(1 + beta * m, 0.01)
            elif a.kind in ("dual", "rot10"):
                row["SOXX"] = row0["SOXX"] * (1 + beta * m)
                row["SOXL"] = row0["SOXL"] * max(1 + 3 * beta * m, 0.01)
        return (row,) + _simulate_day(a, model, book, ts, row, fg, first)

    row, m1, b1, s0, flat = at(0.0)
    lines, notes, P = [], [], row0[a.lev]

    def ln(m):
        r, _, b, s, od = at(m)
        x = r[a.lev]
        ref = "" if own else f"{a.ref} ${r[a.ref]:,.2f}"
        text = s["why"] or " + ".join(dict.fromkeys(o.why for o in od)) or ("사고팔 구간이 아님" if own else s["state"])
        return Line("up" if m > 0 else "down", text, x, x / P - 1, ref, od)

    if a.kind == "rebal":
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
    elif a.kind == "rsi2":
        _rsi2_plan(a, model, book, ts, s0, P, lines, notes)
    else:
        def key(r):
            """(목표 비중, 1% 넘는 주문의 종류별 금액 비율)"""
            rw, _, b, s, od = r
            eq = max(b.value(rw), 1e-9)
            amt = {(o.side, o.ticker): o.qty * o.price / eq for o in od if o.qty * o.price / eq > 0.01 or not s.get("w")}
            return tuple((s.get("w") or {}).get(t, 0.0) for t in a.assets), amt

        def same(x, y):
            if x[1].keys() != y[1].keys() or max(abs(i - j) for i, j in zip(x[0], y[0])) > 0.05:
                return False
            return bool(x[0] and max(x[0]) > 0) or all(abs(v - y[1][k]) <= max(0.25 * v, 0.004) for k, v in x[1].items())
        width = 0.0075 if own else 0.0025                # 한 칸 (own: 그 종목 ±30%, 아니면 지수 ±10%)
        for sign in (1, -1):
            last, n = key(at(0.0)), 0
            for i in range(1, 41):
                m = sign * i * width
                now = key(at(m))
                if same(last, now):
                    continue
                lo, hi = m - sign * width, m
                for _ in range(12):
                    mid = (lo + hi) / 2
                    lo, hi = (mid, hi) if same(last, key(at(mid))) else (lo, mid)
                lines.append(ln(hi))
                last, n = key(at(hi)), n + 1
                if n >= 4:
                    break
        lines.sort(key=lambda l: -l.price)
        lines.sort(key=lambda l: l.side != "up")
        if a.kind in ("dual", "dca", "schd"):
            x = _month_note(a, b1, date)
            if x:
                notes.append(x)
        if own:
            if lines:
                notes.append(f"{a.lev} 종가만 보고 판단해요. 마감 직전 가격이 들어가는 줄대로 주문하세요.")
            elif a.kind in ("scale", "infinite") and not first:
                notes.append(f"{a.lev}가 하루 ±30% 안에서 움직이면 할 일이 바뀌지 않아요.")
        elif not lines and not (a.kind == "dual" and next_session(date).month == date.month):
            notes.append(f"{a.ref}가 하루 ±10% 안에서 움직이면 할 일이 바뀌지 않아요.")
        elif lines:
            notes.append(f"판단 기준은 {a.ref} 종가예요. {a.lev} 가격은 {a.ref} 변동의 3배로 계산한 근사치예요.")
    return Plan(date, session_text(date), flat, b1.note or s0["state"], lines, notes), m1, b1, row


def _closing_plan(book, date: dt.date, px: dict) -> Plan:
    """종료일 계획: 신호와 상관없이 전량 매도"""
    od = [Order("매도", t, q, px[t], "운용 종료 · 전량 매도") for t, q in book.sh.items()]
    return Plan(date, session_text(date), od, "운용 종료일 · 전량 매도" if od else "운용 종료일 · 팔 주식 없음", [],
                ["종료일에는 매매법 신호와 상관없이 모두 팔아 현금으로 바꾸고, 세후 수익률을 확정해요."], True)


def start_run(sg: Signals, close: pd.DataFrame, div: pd.DataFrame | None, start, capital: float,
              fee: float = FEE, tax: bool = False, end=None) -> Run:
    a = sg.algo
    s_day = session_on_or_after(max(pd.Timestamp(start), MODEL_START, sg.index[0]).date())     # SCHD 는 상장일(2011-10-20)부터
    cols = _cols(a)
    c = close[cols].reindex(sg.index)
    book = Book(capital, fee, tax)
    dates = sg.index[sg.index >= pd.Timestamp(s_day)]
    off = len(sg.index) - len(dates)
    data_date = sg.index[-1].date()
    e_day = max(session_on_or_before(pd.Timestamp(end).date()), s_day) if end else None
    ended = bool(e_day and len(dates) and data_date >= e_day)
    if ended:
        dates = dates[dates <= pd.Timestamp(e_day)]
    end_tax = 0.0
    rows, trades, tax_paid, today = [], [], 0.0, []
    c = c.iloc[:off + len(dates)]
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
        if ended and i == len(dates) - 1:
            for t in list(book.sh):
                od = od + book._sell(t, book.sh[t], px[t], "운용 종료 · 전량 매도")
            today = od
        else:
            today = od + book.trade(a, d, px, sg.sig[off + i], i == 0)
        trades += [dict(date=d, side=o.side, ticker=o.ticker, qty=o.qty, price=o.price, amount=o.qty * o.price, gain=o.gain, why=o.why)
                   for o in today]
        rows.append(dict(equity=book.value(px), cash=book.cash, hold=capital * px[a.lev] / recs[0][a.lev],
                         **{t: book.sh.get(t, 0) * px[t] for t in a.assets}))
    if ended:
        end_tax = book.unpaid_tax()
        if end_tax:
            trades.append(dict(date=dates[-1], side="세금", ticker="-", qty=0, price=0.0, amount=end_tax, gain=0.0,
                               why="운용 종료 정산: 아직 내지 않은 실현이익의 22%"))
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
    gross = eq
    if ended:                                    # 세후 확정. 비교용 '그냥 보유'도 같은 날 팔아 세금을 낸 값
        eq, book.cash = eq - end_tax, book.cash - end_tax
        hold -= max(hold, 0.0) * TAX_RATE
    last = c.index[-1].date()
    run = Run(a, s_day, float(capital), bool(len(hist)), last, hist, trades, dict(book.sh),
              {t: book.basis[t] / q for t, q in book.sh.items()}, px, book.cash, eq, eq / capital - 1, eq / prev - 1, mdd, hold,
              book.gains.get(last.year, 0.0), tax_paid + end_tax, "운용 종료" if ended else book.note or sg.sig[-1]["state"], _merge(today), [],
              data_date, e_day, ended, gross, end_tax)
    if ended:
        return run
    beta = _beta(close, "SOXL", "QQQ") if a.kind == "plus" else _beta(close, "SOXX", "QQQ") if a.kind in ("dual", "rot10") else 3.0
    d1 = max(next_session(run.last_date), s_day)
    if d1 == e_day:
        run.plans = [_closing_plan(book, d1, px)]
        return run
    p1, m1, b1, r1 = _plan(a, sg.model, book, d1, px, sg.fg_last, not run.started, beta)
    d2 = next_session(d1)
    if d2 == e_day:
        run.plans = [p1, _closing_plan(b1, d2, r1)]
        return run
    p2, *_ = _plan(a, m1, b1, d2, r1, sg.fg_last, False, beta)
    run.plans = [p1, p2]
    return run


def todo(run: Run) -> list[str]:
    """다음 장에 할 일 — 두 화면이 같은 문장을 쓴다"""
    if not run.plans:
        return []
    p, a, out = run.plans[0], run.algo, []
    if p.closing:
        return ([f"운용 종료일이에요. {orders_text(p.orders)} 주문을 종가에 체결되는 주문(LOC·MOC)으로 넣어 모두 현금으로 바꾸세요.",
                 "마감되면 세후 수익률이 확정되고 '종료'로 표시돼요."] if p.orders else
                ["운용 종료일이에요. 팔 주식이 없어 할 일이 없어요. 마감되면 세후 수익률이 확정돼요."])
    c = close_kst(p.date)
    chk = c - dt.timedelta(minutes=10)
    if not run.started:
        out.append(f"개장 전까지 계좌에 ${run.capital:,.0f}를 준비하세요.")
    if a.kind == "rsi2" and p.lines and not any(n.startswith("F&G") for n in p.notes):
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
    if p.lines and a.kind != "rsi2":
        out.append(f"마감 10분 전({day_text(chk)} {chk:%H:%M})에 가격을 확인하고, 아래 표의 가격에 닿았으면 그 줄의 매매로 바꾸세요.")
    elif p.orders and a.kind != "rsi2":
        out.append(f"수량은 마감 10분 전({day_text(chk)} {chk:%H:%M}) 가격으로 한 번 더 맞추면 정확해요.")
    return out


def stale_text(last: dt.date, now_utc=None) -> str:
    want = last_closed_session(now_utc)
    return "" if last >= want else f"시세가 {day_text(last)} 종가까지예요. {day_text(want)} 종가가 들어오면 다시 계산돼요."
