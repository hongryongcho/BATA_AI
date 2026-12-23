"""
SOXL 리밸런싱 — 오늘의 신호 전용 (백테스트 프로그램 ⑮ RSI rebalance 와 같은 규칙)

  첫날 시작 자금의 50% 매수 → 매일 종가 RSI(14)로 목표 주식 비중(≤30 100% · ≥40 20% · 사이 선형)에 맞춰 매매
  종가 체결 · 정수 주식 · 수수료 0.05% · 양도세 22%(다음 해 첫 거래일) · 현금 이자 없음

※ bata_algo.simulate(ALGO_REBAL) 은 목표 비중이 바뀔 때만 매매하는 방식이라 결과가 다름 (백테스트 탭은 그대로 둠).
"""
from __future__ import annotations

import math

import pandas as pd

import bata_algo as ba

START_W = 0.5


def _order(cash: float, held: int, px: float, w: float) -> int:
    """목표 비중 w 에 맞추는 매매 수량 (+매수 / −매도)"""
    q = math.floor(w * (cash + held * px) / px + 1e-9) - held
    return min(q, int(max(cash, 0.0) // (px * (1 + ba.FEE)))) if q > 0 else q


def simulate(prices: pd.DataFrame, lev: str = "SOXL", start: str = ba.START_DATE):
    """Returns (df, trades) — 열 이름은 bata_algo.simulate 와 같음."""
    c = prices[lev].astype(float)
    rsi = ba.rsi_wilder(c, 14)
    cash, held, basis = ba.INIT_CASH, 0, 0.0
    gains: dict[int, float] = {}
    rows, trades, year = [], [], None

    def trade(d, q, px):
        nonlocal cash, held, basis
        if q > 0:
            cost = q * px * (1 + ba.FEE)
            cash, basis = cash - cost, basis + cost
        else:
            avg, got = basis / held, -q * px * (1 - ba.FEE)
            gains[d.year] = gains.get(d.year, 0.0) + got + avg * q
            cash, basis = cash + got, basis + avg * q
        held += q
        trades.append((d, "매수" if q > 0 else "매도", lev, abs(q), px))

    for i, d in enumerate(c.index[c.index >= pd.Timestamp(start)]):
        px, r = float(c[d]), float(rsi[d])
        if year is not None and d.year != year and gains.get(year, 0.0) > 0:
            tax = gains[year] * ba.TAX_RATE
            if cash < tax and held:                 # 현금이 모자라면 주식을 팔아 납부
                trade(d, -min(held, math.ceil((tax - cash) / (px * (1 - ba.FEE)))), px)
            cash -= tax
            trades.append((d, "세금", "22%", 0, tax))
        year = d.year
        if i == 0:
            q = int(cash * START_W // (px * (1 + ba.FEE)))
        else:
            q = _order(cash, held, px, ba.rebal_weight(r)) if r == r else 0
        if q:
            trade(d, q, px)
        rows.append({"날짜": d, "close": px, "equity": cash + held * px, "shares": held, "cash": cash, "rsi": r})
    return pd.DataFrame(rows), pd.DataFrame(trades, columns=["날짜", "구분", "종목", "수량", "가격"])


def today(prices: pd.DataFrame, lev: str = "SOXL", sim=None) -> dict:
    """오늘 매매 · 목표 비중 · 내일 종가별 목표 비중과 매매 수량"""
    df, tr = sim if sim is not None else simulate(prices, lev)
    x = df.iloc[-1]
    cash, held, close, rsi = float(x["cash"]), int(x["shares"]), float(x["close"]), float(x["rsi"])
    t = tr[(tr["날짜"] == x["날짜"]) & tr["구분"].isin(["매수", "매도"])]
    c = prices[lev].astype(float)

    def at(px: float, r: float) -> dict:
        w = ba.rebal_weight(r)
        return {"px": px, "pct": (px / close - 1) * 100, "rsi": r, "w": w, "qty": _order(cash, held, px, w)}

    d = c.diff()
    ag = float(d.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean().iloc[-1])
    al = float((-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean().iloc[-1])
    levels = [close * 1.1, close * 0.9] + [ba._rsi_trigger_price(close, ag, al, k) for k in (40, 35, 30)]
    lines = []
    for px in sorted((p for p in levels if p and 0.0005 < abs(p / close - 1) <= 0.6), reverse=True):
        nxt = pd.concat([c, pd.Series([px], index=[c.index[-1] + pd.Timedelta(days=1)])])
        lines.append(at(px, float(ba.rsi_wilder(nxt, 14).iloc[-1])))
    eq = float(x["equity"])
    return {"date": x["날짜"], "close": close, "rsi": rsi, "target": ba.rebal_weight(rsi), "cash": cash, "shares": held,
            "cash_pct": cash / eq * 100 if eq > 0 else 100.0,
            "action": " / ".join(f"{r.종목} {r.수량:,}주 {r.구분}" for r in t.itertuples()) or "유지 (매매 없음)",
            "flat": at(close, rsi), "lines": lines}
