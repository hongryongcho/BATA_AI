"""
바타매매법 / 바타+RSI 교차 — 백테스트 & 오늘의 신호 (자체 완결 모듈)

기준 문서: 바타매매법 소개 문서 (Google Docs)
- 종가 기준 일일 판단, 신호일 종가 체결
- TQQQ ← 기준지수 QQQ, SOXL ← 기준지수 SOXX, 안전자산 GLD
- 백테스트: 2011-01-03 시작, $10,000, 정수 주식, 수수료 편도 0.05%,
  양도세 22% (다음 해 첫 거래일에 전년도 실현손익 순이익 기준 납부), 현금 이자 없음

※ 기존 알고리즘 파일(create_qqq_guard_daily.py 등)은 건드리지 않는 독립 모듈.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

START_DATE = "2011-01-03"
INIT_CASH = 10_000.0
FEE = 0.0005
TAX_RATE = 0.22
REBAL_BAND = 0.05   # RSI 구간 비중 재조정 허용 오차(문서에 명시 없음 — 잦은 미세 매매 방지)


@dataclass(frozen=True)
class Params:
    lev: str
    ref: str
    a_sell: float
    a_rebuy: float
    a_split: bool
    b_buy: float
    b_exit: float
    c_cross: float
    c_exit: float
    x_back: float      # 바타+RSI: RSI → 바타 복귀 기준 (레버리지 ETF 자체 RSI)


PARAMS = {
    "TQQQ": Params("TQQQ", "QQQ", 80, 45, True, 35, 45, 55, 50, 50),
    "SOXL": Params("SOXL", "SOXX", 75, 40, False, 30, 50, 50, 45, 65),
}

ALGO_BATA = "바타매매법"
ALGO_HYBRID = "바타+RSI 교차"
ALGOS = [ALGO_BATA, ALGO_HYBRID]            # 오늘의 신호(대응값) 표시 대상
ALGO_REBAL = "바타 리밸런싱"                 # RSI(14) 비중 리밸런싱 (시트 ⑮)
BT_ALGOS = ALGOS + [ALGO_REBAL]             # 백테스트 선택 대상


# ── 지표 ─────────────────────────────────────────────────────────
def rsi_wilder(s: pd.Series, n: int = 14) -> pd.Series:
    d = s.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = up / dn.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(100.0).where(up.notna())


def fill_close_from_intraday(close: pd.DataFrame, tickers: list) -> pd.DataFrame:
    """yfinance 일봉이 장마감 후 ~15시간 NaN인 문제 대응 (데이터 로딩 전용, 신호 로직 무관).
    일봉이 NaN인 날짜를 5분봉의 정규장 마지막 바(15:55 ET)로 채운다. 장중(미마감) 날짜는 채우지 않는다."""
    try:
        import yfinance as yf
        r5 = yf.download(tickers, period="5d", interval="5m", auto_adjust=True,
                         progress=False, group_by="column")
        c5 = r5["Close"] if isinstance(r5.columns, pd.MultiIndex) else r5
        if c5.empty:
            return close
        idx = c5.index
        idx = idx.tz_localize("UTC") if idx.tz is None else idx
        c5.index = idx.tz_convert("America/New_York")
        mins = c5.index.hour * 60 + c5.index.minute
        c5 = c5[(mins >= 570) & (mins <= 955)]          # 09:30 ~ 15:55 ET 바 (정규장)
        for day, g in c5.groupby(c5.index.date):
            ts = pd.Timestamp(day)
            last_bar = g.index[-1].hour * 60 + g.index[-1].minute
            if last_bar < 955:                           # 아직 장 마감 전 → 채우지 않음
                continue
            vals = g.ffill().iloc[-1]
            if ts not in close.index:
                close.loc[ts] = vals
            else:
                for t in tickers:
                    if pd.isna(close.at[ts, t]):
                        close.at[ts, t] = vals[t]
        close = close.sort_index()
    except Exception:
        pass
    return close


def load_prices(lev: str, ref: str, start: str = "2009-01-01") -> pd.DataFrame:
    """종가 DataFrame[ref, lev, GLD] — 세 종목 모두 값이 있는 날만."""
    import yfinance as yf
    raw = yf.download([ref, lev, "GLD"], start=start, auto_adjust=True,
                      progress=False, group_by="column")
    close = raw["Close"] if isinstance(raw.columns, pd.MultiIndex) else raw
    close = close[[ref, lev, "GLD"]].copy()
    close.index = pd.to_datetime(close.index).tz_localize(None)
    close = fill_close_from_intraday(close, [ref, lev, "GLD"]).dropna()
    return close


# ── 바타매매법 상태머신 ──────────────────────────────────────────
# state: UP_HOLD, UP_HALF(A 1차 매도 후 또는 1차 재매수 후), UP_CASH(A 매도 후 달러 대기),
#        SAFE_GLD, SAFE_B(눌림목), SAFE_C(조기진입)
_BATA_W = {  # (레버리지, GLD) 목표 비중, 나머지는 달러
    "UP_HOLD": (1.0, 0.0), "UP_HALF": (0.5, 0.0), "UP_CASH": (0.0, 0.0),
    "SAFE_GLD": (0.0, 1.0), "SAFE_B": (1.0, 0.0), "SAFE_C": (1.0, 0.0),
    "REBAL": (0.0, 0.0),
}
STATE_KO = {
    "UP_HOLD": "상승기 · 레버리지 100%",
    "UP_HALF": "상승기 · 레버리지 50% + 달러 (과열매도·재매수 진행 중)",
    "UP_CASH": "상승기 · 과열매도 후 달러 대기",
    "SAFE_GLD": "안전기 · GLD",
    "SAFE_B": "안전기 · 눌림목매수(B) 레버리지",
    "SAFE_C": "안전기 · 조기진입(C) 레버리지",
    "REBAL": "RSI 리밸런싱",
}


def _bata_step(state: str, p: Params, c, s200, s100, s200_20, rsi, rsi_prev) -> tuple[str, str]:
    """하루 판단 → (새 상태, 사유). 신호가 없으면 사유는 ''."""
    if state.startswith("UP"):
        if c < s200:
            return "SAFE_GLD", "200일선 이탈 → 레버리지 전량 매도, GLD 매수"
        if state == "UP_HOLD" and rsi >= p.a_sell:
            return ("UP_HALF", f"A 과열(RSI {rsi:.0f}≥{p.a_sell:g}) 1차 50% 매도") if p.a_split \
                else ("UP_CASH", f"A 과열(RSI {rsi:.0f}≥{p.a_sell:g}) 전량 매도→달러")
        if state == "UP_HALF" and rsi >= p.a_sell:
            return "UP_CASH", f"A 과열 지속(RSI {rsi:.0f}) 잔여 50% 매도→달러"
        if state == "UP_CASH" and p.a_split and rsi <= p.a_rebuy:
            # 분할 매도(2칸)였으면 재매수도 2번에 나눠 — RSI 기준 이하인 날마다 한 칸 (백테스트 프로그램과 동일)
            return "UP_HALF", f"A 재매수 1/2(RSI {rsi:.0f}≤{p.a_rebuy:g}) 레버리지 50%"
        if state in ("UP_CASH", "UP_HALF") and rsi <= p.a_rebuy:
            return "UP_HOLD", f"A 재매수(RSI {rsi:.0f}≤{p.a_rebuy:g}) 레버리지 100%"
        return state, ""
    # 안전기
    if c > s100:
        return "UP_HOLD", "100일선 회복 → GLD 매도, 레버리지 전량 매수"
    if state == "SAFE_GLD":
        if rsi <= p.b_buy and s200 > s200_20:
            return "SAFE_B", f"B 눌림목(RSI {rsi:.0f}≤{p.b_buy:g}) 레버리지 매수"
        if rsi_prev < p.c_cross <= rsi:
            return "SAFE_C", f"C 조기진입(RSI {p.c_cross:g} 상향돌파) 레버리지 매수"
        return state, ""
    if state == "SAFE_B" and rsi >= p.b_exit:
        return "SAFE_GLD", f"B 반등 매도(RSI {rsi:.0f}≥{p.b_exit:g}) → GLD"
    if state == "SAFE_C" and rsi < p.c_exit:
        return "SAFE_GLD", f"C 종료(RSI {rsi:.0f}<{p.c_exit:g}) → GLD"
    return state, ""


def rebal_weight(r: float) -> float:
    """바타 리밸런싱: RSI(14) ≤30 → 주식 100%, ≥40 → 20%, 사이는 선형."""
    if r <= 30:
        return 1.0
    if r >= 40:
        return 0.2
    return 1.0 - 0.8 * (r - 30) / 10.0


def rebalance_quote(lev: str, cash: float, shares: int, prices: pd.DataFrame | None = None) -> dict:
    """바타 리밸런싱: 직전 종가·RSI(14) 기준 목표 비중 → 매수/매도 수량 (정수 주식, 수수료 0.05%)."""
    if prices is None:
        prices = load_prices(lev, PARAMS[lev].ref)
    c = prices[lev].astype(float)
    rsi = float(rsi_wilder(c, 14).iloc[-1])
    px = float(c.iloc[-1])
    w = rebal_weight(rsi)
    equity = cash + shares * px
    tgt = int(equity * w // (px * (1 + FEE))) if equity > 0 else 0
    # 수수료 포함 후 현금이 부족하지 않도록 보정
    while tgt > shares and cash - (tgt - shares) * px * (1 + FEE) < 0:
        tgt -= 1
    diff = tgt - shares
    if diff > 0:
        cash_after = cash - diff * px * (1 + FEE)
    else:
        cash_after = cash - diff * px * (1 - FEE)   # diff<0 → 매도 대금 유입
    eq_after = cash_after + tgt * px
    return {
        "lev": lev, "date": prices.index[-1], "close": px, "rsi": rsi, "weight": w,
        "equity": equity, "cur_pct": (shares * px / equity * 100) if equity > 0 else 0.0,
        "target_shares": tgt, "diff": diff, "cash_after": cash_after,
        "after_pct": (tgt * px / eq_after * 100) if eq_after > 0 else 0.0,
    }


def _rsi_weight(r: float, mode4: bool) -> tuple[float, bool]:
    """RSI 구간 레버리지 목표 비중과 ④모드 상태."""
    if r <= 30:
        mode4 = True
    elif r >= 55:
        mode4 = False
    if mode4 and r > 35:
        return 0.2, mode4
    if r <= 30:
        return 1.0, mode4
    if r >= 40:
        return 0.2, mode4
    return 1.0 - 0.8 * (r - 30) / 10.0, mode4


# ── 시뮬레이션 ───────────────────────────────────────────────────
def simulate(lev: str, algo: str, start: str = START_DATE, prices: pd.DataFrame | None = None):
    """Returns (df, trades). df: 날짜, close, equity, state, mode, lev_w, gld_w, rsi_ref, rsi_lev"""
    p = PARAMS[lev]
    px = prices if prices is not None else load_prices(lev, p.ref)
    ref, L, G = px[p.ref], px[lev], px["GLD"]
    ind = pd.DataFrame({
        "c": ref, "s200": ref.rolling(200).mean(), "s100": ref.rolling(100).mean(),
        "rsi": rsi_wilder(ref), "rsi_l": rsi_wilder(L),
    })
    ind["s200_20"] = ind["s200"].shift(20)
    ind["rsi_prev"] = ind["rsi"].shift(1)
    dates = ind.index[ind.index >= pd.Timestamp(start)]
    hybrid = algo == ALGO_HYBRID
    rebal = algo == ALGO_REBAL

    cash, nl, ng = INIT_CASH, 0, 0
    basis = {"L": 0.0, "G": 0.0}          # 총 매입원가(평균단가 방식)
    gains: dict[int, float] = {}
    tax_paid_years: set[int] = set()
    state, mode, mode4 = "UP_HOLD", "BATA", False
    last_target = None
    rows, trades = [], []

    def sell(key, qty, price, d):
        nonlocal cash, nl, ng
        held = nl if key == "L" else ng
        qty = min(qty, held)
        if qty <= 0:
            return
        avg = basis[key] / held
        proceeds = qty * price * (1 - FEE)
        gains[d.year] = gains.get(d.year, 0.0) + proceeds - avg * qty
        basis[key] -= avg * qty
        cash += proceeds
        if key == "L":
            nl -= qty
        else:
            ng -= qty
        trades.append((d, "매도", lev if key == "L" else "GLD", qty, price))

    def buy(key, qty, price, d):
        nonlocal cash, nl, ng
        qty = min(qty, int(cash // (price * (1 + FEE))))
        if qty <= 0:
            return
        cost = qty * price * (1 + FEE)
        cash -= cost
        basis[key] += cost
        if key == "L":
            nl += qty
        else:
            ng += qty
        trades.append((d, "매수", lev if key == "L" else "GLD", qty, price))

    for d in dates:
        r = ind.loc[d]
        pl, pg = float(L[d]), float(G[d])
        # 연초 양도세
        if d.year not in tax_paid_years:
            tax_paid_years.add(d.year)
            g = gains.get(d.year - 1, 0.0)
            if g > 0:
                cash -= g * TAX_RATE
                trades.append((d, "세금", "22%", 0, g * TAX_RATE))

        prev_state = state
        state, why = _bata_step(state, p, r.c, r.s200, r.s100, r.s200_20, r.rsi, r.rsi_prev)
        bw = _BATA_W[state]

        force = state != prev_state
        if rebal:
            state, why, mode = "REBAL", "", "RSI"
            w = rebal_weight(float(r.rsi_l))
            target = (w, 0.0)
            if last_target is not None and abs(w - last_target[0]) < REBAL_BAND \
                    and w not in (0.2, 1.0):
                target = last_target
        elif hybrid:
            if mode == "BATA":
                if bw[0] == 0 and _BATA_W[prev_state][0] > 0:
                    mode, mode4 = "RSI", False
                    w, mode4 = _rsi_weight(float(r.rsi_l), mode4)
                    target = (w, 0.0)
                    force = True
                else:
                    target = bw
            else:
                if r.rsi_l >= p.x_back and bw[0] > 0:
                    mode, target, force = "BATA", bw, True
                else:
                    w, mode4 = _rsi_weight(float(r.rsi_l), mode4)
                    target = (w, 0.0)
                    if last_target is not None and abs(w - last_target[0]) < REBAL_BAND \
                            and w not in (0.2, 1.0):
                        target = last_target
                    force = force or target != last_target
        else:
            target = bw

        if target != last_target and (force or last_target is None or mode == "BATA"
                                      or target[0] != last_target[0] or target[1] != last_target[1]):
            eq = cash + nl * pl + ng * pg
            tl = int(max(eq, 0) * target[0] // (pl * (1 + FEE))) if target[0] > 0 else 0
            tg = int(max(eq, 0) * target[1] // (pg * (1 + FEE))) if target[1] > 0 else 0
            if tl < nl:
                sell("L", nl - tl, pl, d)
            if tg < ng:
                sell("G", ng - tg, pg, d)
            if tl > nl:
                buy("L", tl - nl, pl, d)
            if tg > ng:
                buy("G", tg - ng, pg, d)
            last_target = target

        eq = cash + nl * pl + ng * pg
        rows.append({
            "날짜": d, "close": pl, "equity": eq, "state": state, "mode": mode,
            "lev_w": nl * pl / eq if eq else 0.0, "gld_w": ng * pg / eq if eq else 0.0,
            "rsi_ref": float(r.rsi), "rsi_lev": float(r.rsi_l), "why": why,
            "shares_L": nl, "shares_G": ng, "cash": cash,
        })

    df = pd.DataFrame(rows)
    tr = pd.DataFrame(trades, columns=["날짜", "구분", "종목", "수량", "가격"])
    return df, tr


# ── 성과 지표 ────────────────────────────────────────────────────
def perf(df: pd.DataFrame) -> dict:
    eq = df["equity"]
    years = (df["날짜"].iloc[-1] - df["날짜"].iloc[0]).days / 365.25
    mult = eq.iloc[-1] / INIT_CASH
    cagr = (mult ** (1 / years) - 1) * 100 if years > 0 and mult > 0 else 0.0
    mdd = ((eq / eq.cummax()) - 1).min() * 100
    return {"cagr": cagr, "mdd": mdd, "mult": mult, "final": eq.iloc[-1], "years": years}


def yearly_returns(df: pd.DataFrame) -> pd.DataFrame:
    s = df.set_index("날짜")["equity"]
    ye = s.groupby(s.index.year).last()
    prev = ye.shift(1)
    prev.iloc[0] = INIT_CASH
    return pd.DataFrame({"연도": ye.index, "수익률(%)": ((ye / prev) - 1).values * 100,
                         "연말자산($)": ye.values})


# ── 오늘의 신호 ──────────────────────────────────────────────────
def today_signal(lev: str, algo: str, prices: pd.DataFrame | None = None) -> dict:
    df, tr = simulate(lev, algo, prices=prices)
    last = df.iloc[-1]
    prev = df.iloc[-2] if len(df) > 1 else last
    d = last["날짜"]
    todays = tr[tr["날짜"] == d]
    traded = todays[todays["구분"].isin(["매수", "매도"])]
    if len(traded):
        action = " / ".join(f"{r.종목} {r.수량:,}주 {r.구분}" for r in traded.itertuples())
    else:
        action = "유지 (매매 없음)"
    last_trade = tr[tr["구분"].isin(["매수", "매도"])].tail(1)
    if algo == ALGO_HYBRID and last["mode"] == "RSI":
        status = f"RSI 구간 · 레버리지 비중 {last['lev_w']*100:.0f}% (바타 상태: {STATE_KO[last['state']]})"
    elif algo == ALGO_HYBRID:
        status = f"바타 구간 · {STATE_KO[last['state']]}"
    else:
        status = STATE_KO[last["state"]]
    if last["lev_w"] > 0.5:
        hold = f"{lev} 보유"
    elif last["gld_w"] > 0.5:
        hold = "GLD 보유"
    elif last["lev_w"] > 0:
        hold = f"{lev} 일부 + 달러"
    else:
        hold = "달러(현금) 보유"
    eq = float(last["equity"]); cash_ = float(last["cash"])
    stock_pct = (1 - cash_ / eq) * 100 if eq > 0 else 0.0
    return {
        "cash": cash_, "shares_L": int(last["shares_L"]), "shares_G": int(last["shares_G"]),
        "cash_pct": 100 - stock_pct, "stock_pct": stock_pct,
        "date": d, "algo": algo, "lev": lev, "status": status, "action": action,
        "reason": last["why"], "hold": hold, "lev_w": last["lev_w"], "gld_w": last["gld_w"],
        "rsi_ref": last["rsi_ref"], "rsi_lev": last["rsi_lev"], "ref": PARAMS[lev].ref,
        "last_trade": (None if last_trade.empty else last_trade.iloc[0].to_dict()),
        "changed": bool(len(traded)),
        "prev_status": prev["state"],
    }


# ── 내일 예측 (바타매매법 기준 상태 전환 가격대) ─────────────────
def _rsi_trigger_price(c: float, ag: float, al: float, target: float):
    """내일 기준지수 종가가 얼마여야 RSI(14, Wilder)가 target이 되는가."""
    if not (0 < target < 100) or al <= 0 or ag <= 0:
        return None
    rs = target / (100 - target)
    rsi_now = 100 - 100 / (1 + ag / al)
    if target >= rsi_now:
        d = rs * 13 * al - 13 * ag          # 상승폭
        px = c + d
    else:
        d = 13 * ag / rs - 13 * al          # 하락폭
        px = c - d
    return px if px > 0 else None


def tomorrow_outlook(lev: str, algo: str = ALGO_BATA, prices: pd.DataFrame | None = None) -> dict:
    """현재 바타 상태에서 내일 종가 기준으로 상태가 바뀌는 기준지수 가격대."""
    p = PARAMS[lev]
    px = prices if prices is not None else load_prices(lev, p.ref)
    df, _ = simulate(lev, algo, prices=px)
    state = df.iloc[-1]["state"]
    s = px[p.ref]
    c = float(s.iloc[-1])
    d = s.diff()
    ag = float(d.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean().iloc[-1])
    al = float((-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean().iloc[-1])
    rsi = 100 - 100 / (1 + ag / al) if al > 0 else 100.0
    sma200_n = s.rolling(200).mean()
    x200 = float(s.iloc[-199:].sum() / 199)   # 내일 종가 < x200 이면 내일 종가 < 내일 SMA200
    x100 = float(s.iloc[-99:].sum() / 99)
    rising = bool(sma200_n.iloc[-1] > sma200_n.iloc[-21])

    lev_c = float(px[lev].iloc[-1])
    hybrid = algo == ALGO_HYBRID
    rsi_mode = hybrid and df.iloc[-1]["mode"] == "RSI"
    rows = []

    def add(cond, level, action):
        if level is None:
            return
        pct = (level / c - 1) * 100
        # 레버리지 ETF는 일간 3배 추종 → 내일 하루 기준 근사
        lev_px = lev_c * (1 + 3 * pct / 100)
        rows.append({"조건": cond, "기준가": level, "현재대비": pct, "행동": action,
                     "레버리지가": max(lev_px, 0.0), "레버리지대비": (max(lev_px, 0.0) / lev_c - 1) * 100})

    def add_lev(cond, target, action):
        """레버리지 자체 RSI 기준 트리거 (레버리지 가격 직접 산출)"""
        dl = px[lev].diff()
        agl = float(dl.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean().iloc[-1])
        all_ = float((-dl.clip(upper=0)).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean().iloc[-1])
        lp = _rsi_trigger_price(lev_c, agl, all_, target)
        if lp is None:
            return
        rows.append({"조건": cond, "기준가": None, "현재대비": None, "행동": action,
                     "레버리지가": lp, "레버리지대비": (lp / lev_c - 1) * 100})

    if rsi_mode:
        add_lev("RSI(레버리지) ≤ 30", 30, "레버리지 100% 비중")
        add_lev("RSI(레버리지) ≥ 40", 40, "레버리지 20% 비중")
        add(f"{p.ref} 종가 > 100일선", x100, "바타 복귀 후보 (GLD→레버리지)")
        if state == "SAFE_GLD":
            if rising:
                add(f"RSI ≤ {p.b_buy:g} (눌림목 B)", _rsi_trigger_price(c, ag, al, p.b_buy), "바타 복귀 후보")
            if rsi < p.c_cross:
                add(f"RSI {p.c_cross:g} 상향돌파 (C)", _rsi_trigger_price(c, ag, al, p.c_cross), "바타 복귀 후보")
        add_lev(f"RSI(레버리지) ≥ {p.x_back:g} (복귀 필수)", p.x_back,
                "위 바타 조건과 동시 충족 시 바타 구간 복귀")
    elif state.startswith("UP"):
        add(f"{p.ref} 종가 < 200일선", x200, "레버리지 전량 매도 → GLD")
        if state == "UP_HOLD":
            add(f"RSI ≥ {p.a_sell:g} (과열)", _rsi_trigger_price(c, ag, al, p.a_sell),
                "레버리지 50% 매도" if p.a_split else "레버리지 전량 매도 → 달러")
        elif state == "UP_HALF":
            add(f"RSI ≥ {p.a_sell:g}", _rsi_trigger_price(c, ag, al, p.a_sell), "잔여 50% 매도 → 달러")
            add(f"RSI ≤ {p.a_rebuy:g}", _rsi_trigger_price(c, ag, al, p.a_rebuy), "레버리지 100% 재매수")
        else:
            add(f"RSI ≤ {p.a_rebuy:g}", _rsi_trigger_price(c, ag, al, p.a_rebuy),
                "레버리지 50% 재매수" if p.a_split else "레버리지 100% 재매수")
    else:
        add(f"{p.ref} 종가 > 100일선", x100,
            "GLD 매도 → 레버리지 전량 매수" if state == "SAFE_GLD" else "상승기 전환 (보유 유지)")
        if state == "SAFE_GLD":
            if rising:
                add(f"RSI ≤ {p.b_buy:g} (눌림목 B)", _rsi_trigger_price(c, ag, al, p.b_buy), "레버리지 매수")
            if rsi < p.c_cross:
                add(f"RSI {p.c_cross:g} 상향돌파 (C)", _rsi_trigger_price(c, ag, al, p.c_cross), "레버리지 매수")
        elif state == "SAFE_B":
            add(f"RSI ≥ {p.b_exit:g} (반등)", _rsi_trigger_price(c, ag, al, p.b_exit), "레버리지 매도 → GLD")
        elif state == "SAFE_C":
            add(f"RSI < {p.c_exit:g}", _rsi_trigger_price(c, ag, al, p.c_exit), "레버리지 매도 → GLD")

    if hybrid and not rsi_mode:
        for r_ in rows:
            if "매도" in r_["행동"] and "재매수" not in r_["행동"] and "GLD 매도" not in r_["행동"]:
                r_["행동"] = "RSI 구간 전환 (" + r_["행동"] + " 대신 레버 RSI 비중)"
    # ── 현 보유 기준 예상 매매 수량 + 가장 가까운 매수/매도 지점 표시 ──
    last = df.iloc[-1]
    nl, ng, cash = int(last["shares_L"]), int(last["shares_G"]), float(last["cash"])
    gld_c = float(px["GLD"].iloc[-1])
    for r_ in rows:
        a = r_["행동"]
        if "RSI 구간 전환" in a:
            w = None
        elif "20% 비중" in a:
            w = 0.2
        elif ("50% 매도" in a and "잔여" not in a) or "50% 재매수" in a:
            w = 0.5
        elif "매도" in a and "재매수" not in a and "GLD 매도" not in a:
            w = 0.0
        else:
            w = 1.0
        lp = r_["레버리지가"]
        if w is None or lp <= 0:
            r_["구분"], r_["수량"] = "-", 0
            continue
        eq_at = cash + ng * gld_c + nl * lp
        tl = int(max(eq_at, 0) * w // (lp * (1 + FEE))) if w > 0 else 0
        q = tl - nl
        if nl and abs(q) < 0.10 * nl:      # 비중 변화 미미 → 유지
            q = 0
        r_["구분"] = "매수" if q > 0 else ("매도" if q < 0 else "-")
        r_["수량"] = abs(q)
    for kind in ("매수", "매도"):
        cand = [r_ for r_ in rows if r_["구분"] == kind and r_["수량"] > 0]
        if cand:
            min(cand, key=lambda r_: abs(r_["레버리지대비"]))["근접"] = True
    return {
        "shares_L": nl, "shares_G": ng, "cash": cash,
        "lev": lev, "ref": p.ref, "state": STATE_KO[state], "close": c, "rsi": rsi,
        "sma200": float(sma200_n.iloc[-1]), "sma100": float(s.rolling(100).mean().iloc[-1]),
        "sma200_rising": rising, "triggers": rows, "lev_close": lev_c, "rsi_mode": rsi_mode,
    }
