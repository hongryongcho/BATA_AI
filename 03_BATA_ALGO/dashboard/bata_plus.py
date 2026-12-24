"""
⑱ 바타 플러스 — 백테스트 & 오늘의 신호 (자체 완결 모듈)

기준 문서: BATA 플러스 (⑱) 알고리즘 사양서 (2026-12-17, Google Docs)
  ⑬ 바타매매법 TQQQ(bata_algo 의 상태머신 그대로) 위에 세 장치를 순서대로 덧씌움
   ① 12월 200일선 필터   ② 대피 중 저점매수(B)·조기진입(C)은 SOXL   ③ 변동성 목표 100% (넘친 몫은 GLD)
  체결: 신호일 종가 · 수수료 0.05% · 양도세 22%(다음 해 첫 거래일) · 정수 주식 · $10,000 · 2011-01-03~

※ bata_algo.py / create_qqq_guard_daily.py 등 기존 알고리즘 파일은 수정하지 않는 독립 모듈 (bata_algo 는 import 만).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import bata_algo as ba
from algo_run import next_session

ASSETS = ["TQQQ", "SOXL", "GLD"]
PARAMS = dict(use_dec=1, dip_soxl=2, use_vol=1, vol_target=100.0, vol_win=20, band=5.0)
ALGO_NAME = "바타 플러스"


def load_prices(start: str = "2009-01-01") -> pd.DataFrame:
    """종가 DataFrame[QQQ, TQQQ, SOXL, GLD] — 네 종목 모두 값이 있는 날만."""
    import yfinance as yf
    raw = yf.download(["QQQ"] + ASSETS, start=start, auto_adjust=True, progress=False, group_by="column")
    close = raw["Close"] if isinstance(raw.columns, pd.MultiIndex) else raw
    close = close[["QQQ"] + ASSETS].copy()
    close.index = pd.to_datetime(close.index).tz_localize(None)
    return ba.fill_close_from_intraday(close, ["QQQ"] + ASSETS).dropna()


# ── ⑬ 바타매매법 TQQQ 상태 (bata_algo._bata_step 재사용) ───────────
def bata_states(px: pd.DataFrame, start: str = ba.START_DATE) -> pd.DataFrame:
    p = ba.PARAMS["TQQQ"]
    q = px["QQQ"]
    ind = pd.DataFrame({"c": q, "s200": q.rolling(200).mean(), "s100": q.rolling(100).mean(), "rsi": ba.rsi_wilder(q)})
    ind["s200_20"] = ind["s200"].shift(20)
    ind["rsi_prev"] = ind["rsi"].shift(1)
    state, rows = "UP_HOLD", []
    for d in ind.index[ind.index >= pd.Timestamp(start)]:
        r = ind.loc[d]
        state, why = ba._bata_step(state, p, r.c, r.s200, r.s100, r.s200_20, r.rsi, r.rsi_prev)
        rows.append((d, state, why))
    return pd.DataFrame(rows, columns=["date", "state", "why"]).set_index("date")


def target_weights(px: pd.DataFrame, S: pd.DataFrame, prm: dict | None = None):
    """(목표 비중[TQQQ,SOXL,GLD], 표시용 info). 나머지는 현금(달러)."""
    p = dict(PARAMS, **(prm or {}))
    idx = S.index
    n = len(idx)
    W = np.zeros((n, 3))
    soxl = np.zeros(n, bool)
    dip = np.zeros(n, bool)
    states = S["state"].to_numpy()
    for i, st in enumerate(states):
        # ⑬ 기본 비중 (TQQQ 2분할·달러 보관)
        if st == "UP_HOLD":
            W[i, 0] = 1.0
        elif st == "UP_HALF":
            W[i, 0] = 0.5
        elif st == "SAFE_GLD":
            W[i, 2] = 1.0
        elif st in ("SAFE_B", "SAFE_C"):
            W[i, 0] = 1.0
            if p["dip_soxl"] and (st == "SAFE_B" or p["dip_soxl"] >= 2):
                W[i, 1], W[i, 0] = 1.0, 0.0
                soxl[i] = True
                dip[i] = st == "SAFE_B"
    # ① 12월 200일선 필터
    q = px["QQQ"].reindex(idx)
    q200 = px["QQQ"].rolling(200).mean().reindex(idx)
    DEC = np.zeros(n, bool)
    fix_now = None
    if p["use_dec"]:
        mo = idx.month
        nxt = np.r_[mo[1:], next_session(idx[-1].date()).month]      # 마지막 날은 거래일 달력으로 다음 달 여부 판단
        fix = None
        for i in range(n):
            last_nov = mo[i] == 11 and nxt[i] == 12
            last_dec = mo[i] == 12 and nxt[i] != 12
            if last_nov:
                fix = 0 if q.iloc[i] > q200.iloc[i] else 2
            if fix is not None and (last_nov or (mo[i] == 12 and not last_dec)):
                W[i] = 0.0
                W[i, fix] = 1.0
                DEC[i] = True
            if last_dec:
                fix = None
        fix_now = fix
    # ③ 변동성 목표
    RV = np.full(n, np.nan)
    if p["use_vol"]:
        ret = px[["TQQQ", "SOXL"]].reindex(idx).pct_change()
        lev = W[:, 0] + W[:, 1]
        rT, rS = ret["TQQQ"].to_numpy(), ret["SOXL"].to_numpy()
        with np.errstate(invalid="ignore", divide="ignore"):
            pr = np.where(lev > 0, (W[:, 0] * rT + W[:, 1] * rS) / np.where(lev > 0, lev, 1), 0.5 * rT + 0.5 * rS)
        RV = (pd.Series(pr, index=idx).rolling(int(p["vol_win"])).std() * np.sqrt(252)).to_numpy()
        k = np.where(RV == RV, np.minimum(1.0, (p["vol_target"] / 100) / np.where(RV > 0, RV, np.inf)), 1.0)
        W[:, 2] += lev * (1 - k)
        W[:, 0] *= k
        W[:, 1] *= k
    Wd = pd.DataFrame(W, index=idx, columns=ASSETS)
    info = pd.DataFrame({"state": S["state"], "why": S["why"], "dec": DEC, "soxl": soxl, "dip": dip, "rv": RV}, index=idx)
    info.attrs["dec_fix"] = fix_now
    return Wd, info


# ── 시뮬레이션 ────────────────────────────────────────────────────
def simulate(px: pd.DataFrame | None = None, prm: dict | None = None, start: str = ba.START_DATE):
    """Returns (df, trades, W, info). df: 날짜, equity, 보유수량/비중, cash"""
    p = dict(PARAMS, **(prm or {}))
    px = px if px is not None else load_prices()
    S = bata_states(px, start)
    S = S[S.index.isin(px.index)]
    W, info = target_weights(px, S, p)
    P = px[ASSETS].reindex(W.index)

    cash = ba.INIT_CASH
    sh = np.zeros(3)
    basis = np.zeros(3)
    gains: dict[int, float] = {}
    taxed: set[int] = set()
    prev_w = None
    rows, trades = [], []

    for d in W.index:
        price = P.loc[d].to_numpy(dtype=float)
        if d.year not in taxed:
            taxed.add(d.year)
            g = gains.get(d.year - 1, 0.0)
            if g > 0:
                cash -= g * ba.TAX_RATE
                trades.append((d, "세금", "22%", 0, g * ba.TAX_RATE))
        w = W.loc[d].to_numpy()
        eq = cash + float(sh @ price)
        force = prev_w is None or np.abs(w - prev_w).max() > 0.01
        cur = sh * price / eq if eq > 0 else np.zeros(3)
        if force or np.abs(cur - w).max() > p["band"] / 100:
            tgt = np.floor(np.maximum(eq, 0) * w / (price * (1 + ba.FEE))).astype(int)
            for k in range(3):                               # 줄일 자산 먼저 매도
                if tgt[k] < sh[k]:
                    q = sh[k] - tgt[k]
                    avg = basis[k] / sh[k]
                    proceeds = q * price[k] * (1 - ba.FEE)
                    gains[d.year] = gains.get(d.year, 0.0) + proceeds - avg * q
                    basis[k] -= avg * q
                    sh[k] -= q
                    cash += proceeds
                    trades.append((d, "매도", ASSETS[k], int(q), price[k]))
            for k in range(3):                               # 그다음 현금 안에서 매수
                if tgt[k] > sh[k]:
                    q = min(int(tgt[k] - sh[k]), int(cash // (price[k] * (1 + ba.FEE))))
                    if q > 0:
                        cost = q * price[k] * (1 + ba.FEE)
                        cash -= cost
                        basis[k] += cost
                        sh[k] += q
                        trades.append((d, "매수", ASSETS[k], q, price[k]))
        prev_w = w
        eq = cash + float(sh @ price)
        rows.append({"날짜": d, "equity": eq, "cash": cash, "shares_T": int(sh[0]), "shares_S": int(sh[1]),
                     "shares_G": int(sh[2]), "w_T": w[0], "w_S": w[1], "w_G": w[2]})
    df = pd.DataFrame(rows)
    tr = pd.DataFrame(trades, columns=["날짜", "구분", "종목", "수량", "가격"])
    return df, tr, W, info


def _state_text(i: pd.Series) -> str:
    if i["dec"]:
        return "12월 200일선 필터 구간 (12월 마지막 거래일 전까지 고정)"
    return ba.STATE_KO.get(i["state"], i["state"]) + (" → SOXL 저점매수" if i["soxl"] and i["dip"]
                                                      else " → SOXL 조기진입" if i["soxl"] else "")


def _next_bday(d: pd.Timestamp) -> pd.Timestamp:
    return pd.Timestamp(next_session(d.date()))            # 미국 휴장일 제외


def outlook(px: pd.DataFrame, prm: dict | None, sim) -> dict:
    """내일 종가가 QQQ 기준 ±x% 일 때 목표 비중이 바뀌는 지점 (TQQQ 가격은 QQQ 변동의 3배 근사).
    sim = simulate() 결과. 반환: {'ups': [...], 'downs': [...], 'dec_until': 날짜 or None}"""
    p = dict(PARAMS, **(prm or {}))
    df, tr, W, info = sim
    S = info[["state", "why"]]
    last_d = W.index[-1]
    td = _next_bday(last_d)
    c0 = px.iloc[-1]
    ret = px[["QQQ", "SOXL"]].pct_change().tail(60).dropna()
    beta = float(np.clip(ret["SOXL"].cov(ret["QQQ"]) / ret["QQQ"].var(), 1.0, 5.0)) if len(ret) > 20 else 3.0
    ps = ba.PARAMS["TQQQ"]
    state0 = S["state"].iloc[-1]
    w0 = W.iloc[-1].to_numpy()
    sh = np.array([df["shares_T"].iloc[-1], df["shares_S"].iloc[-1], df["shares_G"].iloc[-1]], float)
    cash = float(df["cash"].iloc[-1])

    def scen(m: float):
        row = pd.DataFrame([{"QQQ": c0["QQQ"] * (1 + m), "TQQQ": c0["TQQQ"] * max(1 + 3 * m, 0.01),
                             "SOXL": c0["SOXL"] * max(1 + beta * m, 0.01), "GLD": c0["GLD"]}], index=[td])
        px2 = pd.concat([px, row])
        q = px2["QQQ"]
        s200, s100 = q.rolling(200).mean(), q.rolling(100).mean()
        r = ba.rsi_wilder(q)
        st_, why = ba._bata_step(state0, ps, q.iloc[-1], s200.iloc[-1], s100.iloc[-1], s200.shift(20).iloc[-1],
                                 r.iloc[-1], r.iloc[-2])
        S2 = pd.concat([S.tail(300), pd.DataFrame([{"state": st_, "why": why}], index=[td])])
        W2, i2 = target_weights(px2, S2, p)
        return W2.iloc[-1].to_numpy(), px2.iloc[-1][ASSETS].to_numpy(dtype=float), i2.attrs.get("dec_fix")

    def trades(w, price):
        eq = cash + float(sh @ price)
        tgt = np.floor(np.maximum(eq, 0) * w / (price * (1 + ba.FEE))).astype(int)
        out = []
        for k, t in enumerate(ASSETS):
            d = int(tgt[k] - sh[k])
            if d != 0 and abs(d) >= max(1, 0.05 * sh[k]):
                out.append(f"{t} {'매수' if d > 0 else '매도'} {abs(d):,}주")
        return out

    res = {"ups": [], "downs": [], "flat": None, "dec_until": None, "beta": beta, "td": td}
    w, price, _ = scen(0.0)                       # 가격이 그대로여도 비중이 바뀌는 날 (12월 필터가 시작·종료되는 날 등)
    if np.abs(w - w0).max() > 0.05:
        res["flat"] = {"w": w, "trades": trades(w, price)}
        w0 = w
    for sign, key in ((1, "ups"), (-1, "downs")):
        last = w0
        for i in range(1, 81):
            m = sign * i * 0.0025
            w, price, _ = scen(m)
            if np.abs(w - last).max() > 0.05:
                res[key].append({"m": m, "lev_px": float(price[0]), "lev_pct": (price[0] / c0["TQQQ"] - 1) * 100,
                                 "qqq_px": float(c0["QQQ"] * (1 + m)), "w": w, "trades": trades(w, price)})
                last = w
                if len(res[key]) >= 2:
                    break
    if info["dec"].iloc[-1]:
        mo = last_d.month
        res["dec_until"] = pd.bdate_range(last_d, pd.Timestamp(last_d.year, 12, 31))[-1]
    return res


def today_signal(px: pd.DataFrame | None = None, prm: dict | None = None) -> dict:
    p = dict(PARAMS, **(prm or {}))
    px = px if px is not None else load_prices()
    sim = simulate(px, p)
    df, tr, W, info = sim
    last, d = df.iloc[-1], df["날짜"].iloc[-1]
    w, inf = W.iloc[-1], info.iloc[-1]
    traded = tr[(tr["날짜"] == d) & tr["구분"].isin(["매수", "매도"])]
    action = " / ".join(f"{r.종목} {r.수량:,}주 {r.구분}" for r in traded.itertuples()) or "유지 (매매 없음)"
    lt = tr[tr["구분"].isin(["매수", "매도"])].tail(1)
    q = px["QQQ"]
    rv = float(inf["rv"]) if inf["rv"] == inf["rv"] else None
    k = min(1.0, p["vol_target"] / 100 / rv) if (p["use_vol"] and rv) else 1.0
    return {
        "date": d, "equity": float(last["equity"]), "cash": float(last["cash"]), "action": action,
        "changed": bool(len(traded)),
        "target": {"TQQQ": float(w["TQQQ"]), "SOXL": float(w["SOXL"]), "GLD": float(w["GLD"]),
                   "현금": max(0.0, 1 - float(w.sum()))},
        "shares": {"TQQQ": int(last["shares_T"]), "SOXL": int(last["shares_S"]), "GLD": int(last["shares_G"])},
        "price": {t: float(px[t].iloc[-1]) for t in ASSETS},
        "status": _state_text(inf), "base_state": inf["state"], "why": inf["why"],
        "dec": bool(inf["dec"]), "soxl": bool(inf["soxl"]), "rv": rv, "vol_k": k,
        "vol_cut": bool(rv and k < 1 and (w["TQQQ"] + w["SOXL"]) > 0),
        "qqq": float(q.iloc[-1]), "qqq_sma200": float(q.rolling(200).mean().iloc[-1]),
        "qqq_sma100": float(q.rolling(100).mean().iloc[-1]), "rsi": float(ba.rsi_wilder(q).iloc[-1]),
        "last_trade": None if lt.empty else lt.iloc[0].to_dict(),
        "perf": ba.perf(df), "params": p, "outlook": outlook(px, p, sim),
    }


def backtest_frame(px: pd.DataFrame | None = None, prm: dict | None = None):
    """백테스트 탭 호환 (df, trades) — bata_algo.simulate 와 같은 컬럼 이름."""
    px = px if px is not None else load_prices()
    df, tr, W, info = simulate(px, prm)
    d = df.set_index("날짜")
    out = pd.DataFrame({
        "날짜": df["날짜"], "close": px["TQQQ"].reindex(d.index).to_numpy(), "equity": df["equity"],
        "state": info["state"].to_numpy(), "mode": np.where(info["dec"], "12월필터", np.where(info["soxl"], "SOXL", "TQQQ")),
        "lev_w": (df["w_T"] + df["w_S"]).to_numpy(), "gld_w": df["w_G"].to_numpy(),
        "rsi_ref": ba.rsi_wilder(px["QQQ"]).reindex(d.index).to_numpy(),
        "rsi_lev": ba.rsi_wilder(px["TQQQ"]).reindex(d.index).to_numpy(),
        "why": info["why"].to_numpy(), "cash": df["cash"],
    })
    return out, tr
