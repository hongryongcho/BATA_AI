"""
바타매매법 / 바타+RSI 교차 — Streamlit 렌더링 (백테스트 탭 · 오늘의 신호 탭 공용)
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

sys.path.insert(0, str(Path(__file__).parent.parent))
import bata_algo as ba
import bata_plus as bp
import rebal_signal as rs


@st.cache_data(ttl=3600, show_spinner=False)
def _prices(lev: str) -> pd.DataFrame:
    return ba.load_prices(lev, ba.PARAMS[lev].ref)


@st.cache_data(ttl=3600, show_spinner=False)
def _plus_px() -> pd.DataFrame:
    return bp.load_prices()


@st.cache_data(ttl=3600, show_spinner=False)
def _sim_plus():
    return bp.backtest_frame(_plus_px())


@st.cache_data(ttl=600, show_spinner=False)
def _today_plus() -> dict:
    return bp.today_signal(_plus_px())


@st.cache_data(ttl=3600, show_spinner=False)
def _sim(lev: str, algo: str):
    if algo == bp.ALGO_NAME:
        return _sim_plus()
    return ba.simulate(lev, algo, prices=_prices(lev))


@st.cache_data(ttl=600, show_spinner=False)
def _outlook(lev: str, algo: str) -> dict:
    return ba.tomorrow_outlook(lev, algo, prices=_prices(lev))


@st.cache_data(ttl=600, show_spinner=False)
def _today(lev: str, algo: str) -> dict:
    return ba.today_signal(lev, algo, prices=_prices(lev))

ALL_ALGOS = ["RSI(2)+F&G+QQQ가드 (현재)", "바타매매법", "바타+RSI 교차", "바타 리밸런싱", bp.ALGO_NAME]
PERIODS = ["1Y", "3Y", "5Y", "전체"]


def _years_of(period: str):
    return {"1Y": 1, "3Y": 3, "5Y": 5}.get(period)


def _window(s: pd.Series, period: str):
    """자산 시리즈를 기간으로 자름. (잘린 시리즈, 기간 충족 여부)"""
    n = _years_of(period)
    if n is None:
        return s, True
    start = s.index[-1] - pd.DateOffset(years=n)
    ok = s.index[0] <= start + pd.Timedelta(days=7)
    return s[s.index >= start], ok


def _cagr(s: pd.Series):
    if len(s) < 2 or s.iloc[0] <= 0 or s.iloc[-1] <= 0:
        return None
    yrs = (s.index[-1] - s.index[0]).days / 365.25
    return ((s.iloc[-1] / s.iloc[0]) ** (1 / yrs) - 1) * 100 if yrs > 0 else None


@st.cache_data(ttl=600, show_spinner=False)
def _equity_bata(ticker: str) -> dict:
    out = {}
    for a in ba.BT_ALGOS:
        d, _ = _sim(ticker, a)
        out[a] = d.set_index("날짜")["equity"].astype(float)
    try:
        d, _ = _sim_plus()
        out[bp.ALGO_NAME] = d.set_index("날짜")["equity"].astype(float)
    except Exception as e:
        st.warning(f"바타 플러스 로딩 실패: {e}")
    return out


def _equity_all(ticker: str) -> dict:
    """알고리즘별 자산 시리즈 {이름: Series}. 시트 로더는 자체 캐시(종목별), 실패는 캐시하지 않음."""
    out = dict(_equity_bata(ticker))
    name = "RSI(2)+F&G+QQQ가드 (현재)"
    try:
        import data_loader as dl
        d, _ = dl.load_qqq_guard_backtest_data(ticker)
        if d is not None and not d.empty and "total_assets" in d.columns:
            x = d[["날짜", "total_assets"]].copy()
            x["total_assets"] = pd.to_numeric(x["total_assets"], errors="coerce")
            out[name] = x.dropna().drop_duplicates("날짜").set_index("날짜")["total_assets"]
        else:
            st.warning(f"{ticker} '{name}' 시트 데이터를 불러오지 못해 비교에서 제외했습니다.")
    except Exception as e:
        st.warning(f"{ticker} '{name}' 로딩 실패: {e}")
    return {k: out[k] for k in ALL_ALGOS if k in out}


def render_compare(ticker: str, period: str):
    """선택 종목·기간에서 알고리즘별 CAGR 비교 + 최고 알고리즘 표시"""
    st.markdown(f"#### 🏆 {ticker} · {period} 알고리즘별 CAGR 비교")
    eq = _equity_all(ticker)
    rows = []
    for name, s in eq.items():
        w, ok = _window(s, period)
        c = _cagr(w) if ok else None
        mdd = ((w / w.cummax()) - 1).min() * 100 if len(w) > 1 else None
        rows.append({"알고리즘": name, "CAGR(%)": c, "MDD(%)": mdd if ok else None,
                     "구간": f"{w.index[0]:%Y-%m-%d} ~ {w.index[-1]:%Y-%m-%d}" if ok else "데이터 기간 부족"})
    df = pd.DataFrame(rows)
    valid = df.dropna(subset=["CAGR(%)"])
    if valid.empty:
        st.info("비교 가능한 데이터가 없습니다.")
        return
    best = valid.loc[valid["CAGR(%)"].idxmax()]
    st.success(f"🥇 {period} 최고: **{best['알고리즘']}** — CAGR **{best['CAGR(%)']:+.1f}%** (MDD {best['MDD(%)']:.1f}%)")
    df["순위"] = df["CAGR(%)"].rank(ascending=False, method="min")
    df = df.sort_values("CAGR(%)", ascending=False, na_position="last")[["순위", "알고리즘", "CAGR(%)", "MDD(%)", "구간"]]

    def _hl(r):
        return (["background-color: rgba(34,197,94,0.18); font-weight: 600"] * len(r)
                if r["알고리즘"] == best["알고리즘"] else [""] * len(r))
    st.dataframe(df.style.apply(_hl, axis=1).format(
        {"순위": "{:.0f}", "CAGR(%)": "{:+.1f}", "MDD(%)": "{:.1f}"}, na_rep="—"),
        hide_index=True, width="stretch", key=f"cmp_tbl_{ticker}_{period}")

    fig = go.Figure()
    for name, s in eq.items():
        w, ok = _window(s, period)
        if ok and len(w) > 1:
            fig.add_trace(go.Scatter(x=w.index, y=w / w.iloc[0] * 100, name=name, line=dict(width=2)))
    fig.update_yaxes(type="log", title="기간 시작=100 (로그)")
    fig.update_layout(height=360, margin=dict(l=10, r=10, t=20, b=10), hovermode="x unified",
                      legend=dict(orientation="h", y=-0.2))
    st.plotly_chart(fig, use_container_width=True, key=f"cmp_fig_{ticker}_{period}")
    st.caption("바타 계열: 2010~ 시뮬(수수료 0.05%·양도세 22%) / RSI(2) 계열: 구글시트 2021-01~ (비용 모델 상이). "
               "각 알고리즘의 마지막 데이터 기준으로 N년을 역산 · '전체'는 알고리즘별 데이터 기간이 다름.")


def render_backtest(algo: str, ticker: str, period: str):
    with st.spinner(f"{ticker} {algo} 시뮬레이션 중..."):
        try:
            df, trades = _sim(ticker, algo)
        except Exception as e:
            st.error(f"가격 데이터 로딩/시뮬레이션 실패: {e}")
            return
    df_all = df
    n = _years_of(period)
    if n:
        df = df_all[df_all["날짜"] >= df_all["날짜"].iloc[-1] - pd.DateOffset(years=n)].reset_index(drop=True)
    p = ba.perf(df)
    if n:  # 기간 시작 자산 기준 CAGR/누적배수
        base = float(df["equity"].iloc[0])
        p["mult"] = float(df["equity"].iloc[-1]) / base
        yrs = max((df["날짜"].iloc[-1] - df["날짜"].iloc[0]).days / 365.25, 1e-9)
        p["cagr"] = (p["mult"] ** (1 / yrs) - 1) * 100
    st.caption(
        f"{ba.START_DATE} 시작 · 초기 $10,000 · 종가 체결 · 수수료 0.05%(편도) · "
        "양도세 22%(익년 첫 거래일 납부) · 정수 주식 · 현금 이자 없음"
    )
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("CAGR", f"{p['cagr']:+.1f}%")
    c2.metric("MDD", f"{p['mdd']:.1f}%")
    c3.metric("누적 배수", f"{p['mult']:,.1f}배")
    c4.metric("최종 자산", f"${p['final']:,.0f}")

    st.divider()
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=df["날짜"], y=df["equity"], name="자산", line=dict(width=2)))
    fig.update_yaxes(type="log", title="자산 ($, 로그)")
    fig.update_layout(height=420, margin=dict(l=10, r=10, t=30, b=10), hovermode="x unified")
    st.markdown(f"#### 📈 {ticker} · {algo} 자산 곡선 ({period})")
    st.plotly_chart(fig, use_container_width=True, key=f"bt_fig_{ticker}_{algo}_{period}")

    st.divider()

    st.markdown("#### 연도별 수익률")
    yr = ba.yearly_returns(df_all)
    st.dataframe(yr, hide_index=True, width="stretch")

    with st.expander(f"🧾 매매 내역 ({len(trades):,}건)"):
        t = trades.sort_values("날짜", ascending=False) if len(trades) else trades
        st.dataframe(t, hide_index=True, width="stretch", height=380)

    with st.expander("📋 최근 30일 상태"):
        cols = ["날짜", "close", "equity", "state", "mode", "lev_w", "gld_w", "rsi_ref", "rsi_lev", "why"]
        r = df.tail(30).sort_values("날짜", ascending=False)[cols]
        st.dataframe(r, hide_index=True, width="stretch")


def _trade_txt(lev: str, kind: str, qty, dpct: float, action: str) -> str:
    """예: '▼ 하방 · GLD→TQQQ 매수 1,234주' / '▲ 상방 · TQQQ 매도 500주'"""
    if kind not in ("매수", "매도") or not qty:
        return "-"
    arrow = "▼ 하방" if dpct < 0 else "▲ 상방"
    if kind == "매수":
        src = "GLD→" if "GLD 매도" in action else ""
        what = f"{src}{lev} 매수"
    else:
        what = f"{lev}→GLD 매도" if "GLD" in action else f"{lev} 매도"
    return f"{arrow} · {what} {int(qty):,}주"


def _short_cond(cond: str, ref: str, lev: str) -> str:
    c = (cond.replace("RSI(레버리지)", f"{lev}RSI").replace(" 종가", "")
         .replace("(복귀 필수)", "·필수").replace("상향돌파", "돌파")
         .replace("(눌림목 B)", "·눌림B").replace("(C)", "·C")
         .replace(" ≤ ", "≤").replace(" ≥ ", "≥").replace(" > ", ">").replace(" < ", "<"))
    return c.replace(ref, ref)


def _short_act(lev: str, kind: str, action: str) -> str:
    a = action.replace("레버리지", lev)
    if "복귀" in a:
        return "바타복귀"
    if kind == "매수":
        return f"GLD→{lev}" if "GLD 매도" in a else lev
    if kind == "매도":
        return f"{lev}→GLD" if "GLD" in a else lev
    return a.replace(" 비중", "").replace(lev + " ", lev)


def _trigger_html(lev: str, o: dict) -> str:
    """모바일용 컴팩트 표: 가격(방향·변동률) | 조건 | 매매(수량)"""
    css = ("<style>.bt{width:100%;border-collapse:collapse;font-size:.82rem;line-height:1.25}"
           ".bt th{font-weight:500;opacity:.6;text-align:left;padding:2px 4px;font-size:.72rem}"
           ".bt td{padding:5px 4px;border-top:1px solid rgba(128,128,128,.2);vertical-align:top}"
           ".bt small{opacity:.65;font-size:.72rem}.bt .b{color:#3b82f6;font-weight:700}"
           ".bt .s{color:#ef4444;font-weight:700}.bt .n{opacity:.8}"
           ".bt .dn{color:#ef4444}.bt .up{color:#22c55e}</style>")
    rows = []
    for t in o["triggers"]:
        kind, qty, d = t["구분"], t["수량"], t["레버리지대비"]
        near = bool(t.get("근접") == True)  # noqa: E712 (NaN 안전)
        arrow, cls = ("▼", "dn") if d < 0 else ("▲", "up")
        bg = ""
        if near:
            bg = (' style="background:rgba(59,130,246,.16)"' if kind == "매수"
                  else ' style="background:rgba(239,68,68,.16)"')
        price = (f"<b>{arrow} ${t['레버리지가']:,.2f}</b><br>"
                 f"<small class='{cls}'>{d:+.1f}%</small>")
        cond = _short_cond(t["조건"], o["ref"], lev)
        if t.get("기준가") == t.get("기준가") and t.get("기준가") is not None:
            cond += f"<br><small>{o['ref']} ${t['기준가']:,.0f}</small>"
        act = _short_act(lev, kind, t["행동"])
        if kind in ("매수", "매도") and qty:
            k = "b" if kind == "매수" else "s"
            trade = f"<span class='{k}'>{kind} {int(qty):,}주</span><br><small>{act}</small>"
        else:
            trade = f"<span class='n'>{act}</span>"
        rows.append(f"<tr{bg}><td>{price}</td><td>{cond}</td><td>{trade}</td></tr>")
    return (css + "<table class='bt'><tr><th>가격</th><th>조건</th><th>매매</th></tr>"
            + "".join(rows) + "</table>")


@st.cache_data(ttl=600, show_spinner=False)
def _last_close(tk: str) -> dict | None:
    """종목별 마지막 확정 종가와 전일 대비 등락율 (일봉 NaN 제외)."""
    import yfinance as yf
    raw = yf.download(tk, period="15d", auto_adjust=False, progress=False, group_by="column")
    c = (raw["Close"][tk] if isinstance(raw.columns, pd.MultiIndex) else raw["Close"])
    c = c.to_frame(tk)
    c.index = pd.to_datetime(c.index).tz_localize(None)
    # 일봉 NaN(장마감 직후 yfinance 지연)은 5분봉 마지막 바로 보완
    c = ba.fill_close_from_intraday(c, [tk])[tk].dropna()
    if len(c) < 2:
        return None
    return {"date": pd.Timestamp(c.index[-1]), "close": float(c.iloc[-1]), "chg": float(c.iloc[-1] / c.iloc[-2] - 1) * 100}


def _close_line(tk: str) -> str:
    try:
        x = _last_close(tk)
        if not x:
            return ""
        col = "#22c55e" if x["chg"] >= 0 else "#ef4444"
        arrow = "▲" if x["chg"] >= 0 else "▼"
        return (f"전일마감({x['date']:%m/%d}) : <b>&#36;{x['close']:,.2f}</b> "
                f"<span style='color:{col}'>{arrow} {x['chg']:+.2f}%</span>")
    except Exception:
        return ""


def _mix_txt(w) -> str:
    names = ["TQQQ", "SOXL", "GLD"]
    parts = [f"{n} {v * 100:.0f}%" for n, v in zip(names, w) if v >= 0.005]
    cash = 1 - float(sum(w))
    if cash >= 0.005:
        parts.append(f"현금 {cash * 100:.0f}%")
    return " · ".join(parts) or "현금 100%"


_HOLD_COL = {"현금": "#64748b", "TQQQ": "#ef4444", "SOXL": "#a855f7", "GLD": "#eab308"}   # 전 박스 공통


def _hold_bar(cash: float, items: list) -> str:
    """오늘 보유 현황 막대 — items: [(종목, 주수, 평가액)]. 위: $현금 · 종목 수량 / 아래: 평가액 비율 막대"""
    parts = [("현금", f"&#36;{max(cash, 0):,.0f}", max(cash, 0.0))]
    parts += [(n, f"{n} {q:,}", max(v, 0.0)) for n, q, v in items if q]
    tot = sum(v for _, _, v in parts) or 1.0
    labels = "".join(f"<span>{t}</span>" for _, t, _ in parts)
    segs = "".join(
        f"<div style='width:{v / tot * 100:.1f}%;background:{_HOLD_COL.get(n, '#8b5cf6')};color:#fff;font-size:.7em;"
        f"text-align:center;line-height:16px;overflow:hidden'>{f'{v / tot * 100:.0f}%' if v / tot >= .12 else ''}</div>"
        for n, _, v in parts if v > 0)
    return ("<div style='display:flex;justify-content:space-between;font-size:.82em;margin-top:2px'>" + labels + "</div>"
            "<div style='display:flex;height:16px;border-radius:4px;overflow:hidden;margin:2px 0 4px'>" + segs + "</div>")


def _plus_box():
    """⑱ 바타 플러스 — 요약 박스 (TQQQ·바타매매법 박스와 같은 형식: 전일마감 / 오늘 / 내일대응)"""
    try:
        s = _today_plus()
    except Exception as e:
        st.warning(f"바타 플러스 실패: {e}")
        return
    sh = s["shares"]
    tags = []
    if s["dec"]:
        tags.append("12월필터")
    if s["soxl"]:
        tags.append("SOXL전환")
    if s["vol_cut"]:
        tags.append(f"변동성×{s['vol_k']:.2f}")
    st.markdown("**🏆 TQQQ** · 바타 플러스 (⑱)")
    st.markdown(_close_line("TQQQ"), unsafe_allow_html=True)
    st.markdown(f"오늘 : **{s['action']}**", unsafe_allow_html=True)
    st.markdown(_hold_bar(s["cash"], [(k, v, v * s["price"][k]) for k, v in sh.items()]), unsafe_allow_html=True)
    st.markdown(f"목표 : <b>{_mix_txt([s['target'][k] for k in ('TQQQ', 'SOXL', 'GLD')])}</b>"
                + (f" <small>({', '.join(tags)})</small>" if tags else ""), unsafe_allow_html=True)
    o = s["outlook"]
    lines = []
    if o.get("flat"):
        lines.append(f"<b>가격 그대로 마감하면 · {', '.join(o['flat']['trades'][:2]) or '비중 조정'} → {_mix_txt(o['flat']['w'])}</b>")
    for key, up in (("ups", True), ("downs", False)):
        for r in o[key]:
            dirn = ("<span style='color:#22c55e'>▲ 상승</span>" if up else "<span style='color:#ef4444'>▼ 하락</span>")
            tr_ = ", ".join(r["trades"][:2]) or "비중 조정"
            lines.append(f"{dirn} &#36;{r['lev_px']:,.2f} ({r['lev_pct']:+.0f}%) · {tr_} → {_mix_txt(r['w'])}")
    if o["dec_until"] is not None:
        lines.insert(0, f"🔒 12월 필터 고정 — {o['dec_until']:%m/%d} 종가에 ⑬ 신호로 복귀 "
                        f"(현재 ⑬: {ba.STATE_KO.get(s['base_state'], s['base_state'])})")
    if not lines:
        lines.append("변화 구간 없음 (±20% 이내)")
    st.markdown("내일대응 :<br>" + "<br>".join(lines), unsafe_allow_html=True)
    st.caption("TQQQ가 = QQQ 변동의 3배 근사 · QQQ RSI/200일선·변동성 목표 반영")


# ── 요약 박스용 미니 자산그래프 + 최근 3개월 월별 수익률 ─────────────
MINI_MONTHS = 6
_UP, _DN = "#22c55e", "#ef4444"


def _pretax(s: pd.Series, tax: pd.Series) -> pd.Series:
    """세전 자산 시리즈: 양도세 납부로 줄어든 날을 손실로 보지 않도록 일별 수익률에서 세금을 제외하고
    다시 이어 붙임. 마지막 값은 현재 자산과 같게 맞춤."""
    t = tax.groupby(level=0).sum().reindex(s.index).fillna(0.0)
    idx = ((s + t) / s.shift(1)).fillna(1.0).cumprod()
    return idx / idx.iloc[-1] * s.iloc[-1]


def _equity_guard(ticker: str) -> pd.Series:
    """RSI(2)+F&G+QQQ가드 세전 자산 시리즈 (구글시트).
    시트 마지막 행의 total_assets 는 올해 추정 양도세가 미리 차감된 값 →
    마지막 행만 현금 + 보유수량×종가로 복원하고, 그 추정분은 납부 세금에서 제외."""
    from data_loader import load_qqq_guard_backtest_data
    d, _ = load_qqq_guard_backtest_data(ticker)
    if d is None or d.empty:
        return pd.Series(dtype=float)
    d = d.drop_duplicates("날짜", keep="last").set_index("날짜")
    s = d["total_assets"].astype(float).copy()
    tax = pd.to_numeric(d["tax_deducted"].astype(str).str.replace(",", ""), errors="coerce").fillna(0.0)
    last = d.iloc[-1]
    gross = float(last["cash"]) + float(last["holdings"]) * float(last["close"])
    if gross > 0:
        est = max(gross - float(s.iloc[-1]), 0.0)
        s.iloc[-1] = gross
        paid = float(tax.iloc[-1]) - est
        tax.iloc[-1] = paid if paid > 1.0 else 0.0   # 1달러 이하는 시트 반올림 오차
    return _pretax(s.dropna(), tax)


def _monthly_returns(s: pd.Series, n: int = 3) -> list:
    """최근 n개월 [(월 Period, 수익률%)] — 최신 달부터. 전월 마지막 거래일 자산 대비."""
    me = s.groupby(s.index.to_period("M")).last()
    r = (me / me.shift(1) - 1).dropna() * 100
    return [(p, float(v)) for p, v in r.iloc[-n:][::-1].items()]


def _pct_html(v: float) -> str:
    return f"<b style='color:{_UP if v >= 0 else _DN}'>{v:+.1f}%</b>"


def _mini_equity(s: pd.Series, key: str):
    """박스 하단: 6개월 자산그래프(소형) + 이번달·지난달·지지난달 수익률"""
    if len(s) < 2:
        st.caption("자산그래프 데이터 없음")
        return
    w = s[s.index >= s.index[-1] - pd.DateOffset(months=MINI_MONTHS)]
    ret = (w.iloc[-1] / w.iloc[0] - 1) * 100
    lo, hi = float(w.min()), float(w.max())
    pad = (hi - lo) * 0.08 or hi * 0.01
    up = ret >= 0
    fig = go.Figure(go.Scatter(
        x=w.index, y=w.values, mode="lines", line=dict(width=2, color=_UP if up else _DN),
        fill="tozeroy", fillcolor="rgba(34,197,94,.12)" if up else "rgba(239,68,68,.12)",
        hovertemplate="%{x|%Y-%m-%d}<br>$%{y:,.0f}<extra></extra>"))
    fig.update_layout(height=120, margin=dict(l=0, r=0, t=4, b=18), showlegend=False, dragmode=False,
                      paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)")
    fig.update_yaxes(visible=False, range=[lo - pad, hi + pad], fixedrange=True)
    fig.update_xaxes(showgrid=False, fixedrange=True, dtick="M1", tickformat="%-m월", tickfont=dict(size=10))
    st.markdown(f"최근 {MINI_MONTHS}개월 자산(세전) : {_pct_html(ret)} <small>({s.index[-1]:%m/%d} 기준)</small>",
                unsafe_allow_html=True)
    st.plotly_chart(fig, use_container_width=True, key=key, config={"displayModeBar": False})
    mr = list(reversed(_monthly_returns(s)))                              # 오래된 달 → 최근 달
    st.markdown(f"{','.join(str(p.month) for p, _ in mr)}월수익 : " + " · ".join(
        f"<span style='white-space:nowrap'>{_pct_html(v)}</span>" for _, v in mr), unsafe_allow_html=True)


def _mini_box(load, key: str):
    """그래프 쪽 오류가 위의 신호 표시를 막지 않도록 분리."""
    try:
        _mini_equity(load(), key)
    except Exception as e:
        st.caption(f"자산그래프 표시 실패: {e}")


def _sim_equity(lev: str, algo: str) -> pd.Series:
    """바타 계열 세전 자산 시리즈."""
    d, tr = _sim(lev, algo)
    tax = tr[tr["구분"] == "세금"].set_index("날짜")["가격"].astype(float)
    return _pretax(d.set_index("날짜")["equity"].astype(float), tax)


@st.cache_data(ttl=600, show_spinner=False)
def _sim_rebal():
    return rs.simulate(_prices("SOXL"))


def _rebal_equity() -> pd.Series:
    d, tr = _sim_rebal()
    tax = tr[tr["구분"] == "세금"].set_index("날짜")["가격"].astype(float)
    return _pretax(d.set_index("날짜")["equity"].astype(float), tax)


def _rebal_box():
    """SOXL 리밸런싱 — 백테스트 프로그램 ⑮ RSI rebalance 와 같은 규칙 (매일 비율 맞춤)"""
    try:
        s = rs.today(_prices("SOXL"), sim=_sim_rebal())
    except Exception as e:
        st.warning(f"SOXL 리밸런싱 실패: {e}")
        return

    def act(q: int) -> str:
        if not q:
            return "<span style='opacity:.5'>—</span>"
        c, w = ("#22c55e", "매수") if q > 0 else ("#ef4444", "매도")
        return f"<b style='color:{c}'>{w} {abs(q):,}주</b>"

    def row(r: dict, now: bool = False) -> str:
        pc = "#22c55e" if r["pct"] > 0 else "#ef4444" if r["pct"] < 0 else "inherit"
        bg = "background:rgba(128,128,128,.15);" if now else ""
        pct = "현재가" if now else f"{r['pct']:+.0f}%"
        return (f"<tr style='{bg}'><td style='text-align:right'>&#36;{r['px']:,.2f}</td>"
                f"<td style='color:{pc}'>{pct}</td><td>{r['rsi']:.0f}</td>"
                f"<td>{r['w'] * 100:.0f}%</td><td>{act(r['qty'])}</td></tr>")

    st.markdown("**🏆 SOXL** · 리밸런싱 (⑮)")
    st.markdown(_close_line("SOXL"), unsafe_allow_html=True)
    st.markdown(f"오늘 : **{s['action']}**", unsafe_allow_html=True)
    st.markdown(_hold_bar(s["cash"], [("SOXL", s["shares"], s["shares"] * s["close"])]), unsafe_allow_html=True)
    st.markdown(f"목표 : <b>주식 {s['target'] * 100:.0f}% · 현금 {100 - s['target'] * 100:.0f}%</b> "
                f"<small>(RSI(14) {s['rsi']:.1f} · {pd.Timestamp(s['date']):%m/%d} 종가)</small>", unsafe_allow_html=True)
    ten = [r for r in s["lines"] if abs(abs(r["pct"]) - 10) < 0.01]       # ±10% 두 줄만 표시
    above = [r for r in ten if r["pct"] > 0]
    below = [r for r in ten if r["pct"] < 0]
    rows = "".join([row(r) for r in above] + [row(r) for r in below])
    st.markdown(
        "내일대응 :<table style='width:100%;font-size:.82em;border-collapse:collapse;margin-top:2px'>"
        f"{rows}</table>", unsafe_allow_html=True)


def render_top_summary():
    """오늘의 신호 최상단 — TQQQ 바타매매법 / SOXL RSI(2)+F&G+QQQ가드 / 바타 플러스 / SOXL 리밸런싱 초간단 요약"""
    cols = st.columns(4)
    with cols[0], st.container(border=True):
        try:
            tk, algo = "TQQQ", "바타매매법"
            s = _today(tk, algo)
            o = _outlook(tk, algo)
            st.markdown(f"**🏆 {tk}** · {algo}")
            st.markdown(_close_line(tk), unsafe_allow_html=True)
            pxl = _prices(tk).iloc[-1]
            st.markdown(f"오늘 : **{s['action']}**", unsafe_allow_html=True)
            st.markdown(_hold_bar(s["cash"], [(tk, s["shares_L"], s["shares_L"] * float(pxl[tk])),
                                              ("GLD", s["shares_G"], s["shares_G"] * float(pxl["GLD"]))]),
                        unsafe_allow_html=True)
            lines = []
            for r in o["triggers"]:
                d = r["레버리지대비"]
                dirn = ("<span style='color:#ef4444'>▼ 하락</span>" if d < 0
                        else "<span style='color:#22c55e'>▲ 상승</span>")
                act = _short_act(tk, r["구분"], r["행동"])
                ln = f"{dirn} &#36;{r['레버리지가']:,.2f} ({d:+.0f}%) · {r['구분']} {act}"
                lines.append(f"<b>{ln}</b>" if r.get("근접") == True else ln)  # noqa: E712
            st.markdown("내일대응 :<br>" + "<br>".join(lines), unsafe_allow_html=True)
        except Exception as e:
            st.warning(f"TQQQ 요약 실패: {e}")
        _mini_box(lambda: _sim_equity("TQQQ", "바타매매법"), "mini_eq_bata")
    with cols[1], st.container(border=True):
        try:
            from data_loader import load_qqq_guard_signals
            g = next((x for x in load_qqq_guard_signals() if x.get("ticker") == "SOXL"), None)
            st.markdown("**🏆 SOXL** · RSI(2)+F&G+QQQ가드")
            st.markdown(_close_line("SOXL"), unsafe_allow_html=True)
            if not g:
                st.warning("SOXL 시트 신호 없음")
            else:
                held = "현금" not in g["current_state"]   # "현금보유" 에도 "보유"가 있어 '현금' 으로 판별
                st.markdown(f"현재 : **{'📦 주식 보유' if held else '💵 현금 보유'}**")
                if held:
                    st.markdown(f"오늘대응 :<br>매도 예약가: <b>&#36;{float(g['sell_limit']):,.2f}</b>",
                                unsafe_allow_html=True)
                else:
                    st.markdown(f"오늘대응 :<br>매수 예약가: <b>&#36;{float(g['buy_limit']):,.2f}</b>",
                                unsafe_allow_html=True)
        except Exception as e:
            st.warning(f"SOXL 요약 실패: {e}")
        _mini_box(lambda: _equity_guard("SOXL"), "mini_eq_soxl")
    with cols[2], st.container(border=True):
        _plus_box()
        _mini_box(lambda: _sim_equity("TQQQ", bp.ALGO_NAME), "mini_eq_plus")
    with cols[3], st.container(border=True):
        _rebal_box()
        _mini_box(_rebal_equity, "mini_eq_rebal")


def render_signals():
    """오늘의 신호 탭 하단 — 알고리즘별 구분 표시"""
    st.divider()
    st.markdown("### 🧭 알고리즘별 오늘의 신호 (바타매매법)")
    st.caption("종가 기준 · 일봉 확정 후 판단 · 가격: yfinance")
    for algo in ba.ALGOS:
        st.markdown(f"#### {algo}")
        cols = st.columns(2)
        for col, lev in zip(cols, ["TQQQ", "SOXL"]):
            with col:
                try:
                    s = _today(lev, algo)
                except Exception as e:
                    st.warning(f"{lev} 신호 계산 실패: {e}")
                    continue
                lt = s["last_trade"]
                lt_txt = "없음" if not lt else (
                    f"{pd.Timestamp(lt['날짜']).strftime('%Y-%m-%d')} {lt['종목']} "
                    f"{int(lt['수량']):,}주 {lt['구분']} @ ${lt['가격']:,.2f}")
                with st.container(border=True):
                    st.markdown(f"**{lev}** · 기준지수 {ba.PARAMS[lev].ref} · {pd.Timestamp(s['date']).strftime('%Y-%m-%d')}")
                    stk = " · ".join(x for x in (
                        f"{lev} {s['shares_L']:,}주" if s["shares_L"] else "",
                        f"GLD {s['shares_G']:,}주" if s["shares_G"] else "") if x) or "0주"
                    (st.warning if s.get("changed") else st.info)(
                        f"오늘 행동: **{s['action']}**  (${s['cash']:,.0f} : {stk})"
                        f"({s['cash_pct']:.0f}:{s['stock_pct']:.0f})%"
                    )
                    st.markdown(
                        f"- 상태: **{s['status']}**\n"
                        f"- 보유: {s['hold']} (레버리지 {s['lev_w']*100:.0f}% / GLD {s['gld_w']*100:.0f}%)\n"
                        f"- 사유: {s['reason']}\n"
                        f"- RSI(14): {ba.PARAMS[lev].ref} {s['rsi_ref']:.1f} / {lev} {s['rsi_lev']:.1f}\n"
                        f"- 최근 매매: {lt_txt}"
                    )
                    if True:
                        try:
                            o = _outlook(lev, algo)
                        except Exception as e:
                            st.caption(f"내일 예측 계산 실패: {e}")
                        else:
                            st.markdown(
                                f"**🔮 내일 변화 구간** ({lev} 현재가 ${o['lev_close']:,.2f})"
                            )
                            if o["triggers"]:
                                st.markdown(_trigger_html(lev, o), unsafe_allow_html=True)
                                st.caption(
                                    f"보유 {lev} {o['shares_L']:,}주 · GLD {o['shares_G']:,}주 · 현금 ${o['cash']:,.0f}  \n"
                                    "음영: 파랑=가까운 매수점 · 빨강=가까운 매도점 · 수량은 그 가격 도달 시 기준"
                                )
                            st.caption("내일 종가 기준 · 기준지수 변동의 3배로 환산한 근사치 (실제 판단은 기준지수 종가 기준)")


def render_rebalance_calc():
    """바타 리밸런싱 — 사용자가 종목/현금/보유수량 입력 → 직전 종가 기준 매수·매도 수량 계산"""
    st.markdown("### ⚖️ 바타 리밸런싱 계산기")
    st.caption("RSI(14) ≤30 → 주식 100% · ≥40 → 20% · 사이 선형. 직전 종가 기준으로 목표 비중에 맞춘 매수/매도 수량을 계산합니다.")
    with st.form("rebal_form"):
        c1, c2, c3 = st.columns(3)
        lev = c1.radio("종목", ["TQQQ", "SOXL"], horizontal=True, key="rb_lev")
        cash = c2.number_input("보유 현금($)", min_value=0.0, value=0.0, step=100.0, key="rb_cash")
        shares = c3.number_input("보유 주식 수", min_value=0, value=0, step=1, key="rb_sh")
        go = st.form_submit_button("계산")
    if not go:
        return
    try:
        q = ba.rebalance_quote(lev, float(cash), int(shares), prices=_prices(lev))
    except Exception as e:
        st.warning(f"계산 실패: {e}")
        return
    if q["equity"] <= 0:
        st.info("현금 또는 보유 주식을 입력하세요.")
        return
    st.markdown(
        f"**{lev}** · 기준일 {q['date']:%Y-%m-%d} · 종가 &#36;{q['close']:,.2f} · RSI(14) **{q['rsi']:.1f}** "
        f"→ 목표 주식 비중 **{q['weight']*100:.0f}%**"
    )
    d = q["diff"]
    if d > 0:
        st.success(f"🟢 **{d:,}주 매수** (목표 보유 {q['target_shares']:,}주)")
    elif d < 0:
        st.error(f"🔴 **{-d:,}주 매도** (목표 보유 {q['target_shares']:,}주)")
    else:
        st.info("유지 (매매 없음)")
    m1, m2, m3 = st.columns(3)
    m1.metric("총 자산", f"${q['equity']:,.0f}")
    m2.metric("현재 주식 비중", f"{q['cur_pct']:.1f}%")
    m3.metric("매매 후 주식:현금", f"{q['after_pct']:.0f} : {100-q['after_pct']:.0f}")
    st.caption(f"매매 후 예상 현금 ${q['cash_after']:,.0f} · 수수료 0.05% 반영 · 정수 주식 · 종가 체결 가정")


def render_plus_signal():
    """오늘의 신호 — ⑱ 바타 플러스 (TQQQ · SOXL · GLD 목표 비중 + 장치별 상태)"""
    st.markdown("### 🚀 TQQQ · 바타 플러스 (⑱)")
    st.caption("⑬ 바타매매법 TQQQ + ① 12월 200일선 필터 + ② 대피 중 저점매수는 SOXL + ③ 변동성 목표 100%(넘친 몫 GLD) · 종가 기준")
    try:
        s = _today_plus()
    except Exception as e:
        st.warning(f"바타 플러스 신호 계산 실패: {e}")
        return
    t, sh, pr = s["target"], s["shares"], s["price"]
    with st.container(border=True):
        st.markdown(f"**기준일 {pd.Timestamp(s['date']).strftime('%Y-%m-%d')}** · 현재 상태: **{s['status']}**")
        (st.warning if s["changed"] else st.info)(
            f"오늘 행동: **{s['action']}**  (모의 자산 ${s['equity']:,.0f})")
        c = st.columns(4)
        for col, name in zip(c, ["TQQQ", "SOXL", "GLD", "현금"]):
            col.metric(f"목표 {name}", f"{t[name] * 100:.0f}%",
                       help=(f"보유 {sh[name]:,}주 · 현재가 ${pr[name]:,.2f}" if name in sh else "달러 보관"))
        st.markdown("**장치 상태**")
        q, s200 = s["qqq"], s["qqq_sma200"]
        dec_txt = ("🟠 **12월 필터 작동 중** — 11월 마지막 거래일 기준 "
                   + ("QQQ > 200일선 → TQQQ 100% 고정" if t["TQQQ"] + t["SOXL"] > 0 else "QQQ ≤ 200일선 → GLD 100% 고정")
                   + " (12월 마지막 거래일 전날까지, 바타 신호 무시)") if s["dec"] else \
                  "⚪ 12월 필터 대기 (11월 마지막 거래일 종가에 QQQ > 200일선이면 TQQQ, 아니면 GLD로 12월 고정)"
        soxl_txt = ("🟠 **SOXL 저점매수 중** — 대피 중 B·C 신호의 레버리지 몫을 SOXL로" if s["soxl"]
                    else "⚪ SOXL 전환 없음 (대피 중 B 저점매수·C 조기진입 시에만)")
        if s["rv"] is None:
            vol_txt = "⚪ 변동성 목표: 데이터 부족"
        elif t["TQQQ"] + t["SOXL"] + (0 if s["vol_cut"] else 0) == 0 and not s["vol_cut"] and t["GLD"] + t["현금"] >= 0.999:
            vol_txt = "⚪ 변동성 목표: 레버리지 미보유 구간이라 해당 없음"
        elif s["vol_cut"]:
            vol_txt = (f"🟠 **변동성 축소** — 실현변동성 {s['rv'] * 100:.0f}% > 목표 {s['params']['vol_target']:.0f}% "
                       f"→ 레버리지 ×{s['vol_k']:.2f}, 줄인 몫은 GLD")
        else:
            vol_txt = f"🟢 변동성 정상 — 실현변동성 {s['rv'] * 100:.0f}% ≤ 목표 {s['params']['vol_target']:.0f}% (축소 없음)"
        st.markdown(f"- {dec_txt}\n- {soxl_txt}\n- {vol_txt}")
        st.markdown(
            f"**⑬ 바타 기본 상태:** {ba.STATE_KO.get(s['base_state'], s['base_state'])}"
            + (f" · 사유: {s['why']}" if s["why"] else "")
            + f"  \nQQQ ${q:,.2f} · 200일선 ${s200:,.2f} ({(q / s200 - 1) * 100:+.1f}%) · "
              f"100일선 ${s['qqq_sma100']:,.2f} · RSI(14) {s['rsi']:.1f}")
        lt = s["last_trade"]
        st.caption("최근 매매: " + ("없음" if not lt else
                   f"{pd.Timestamp(lt['날짜']).strftime('%Y-%m-%d')} {lt['종목']} {int(lt['수량']):,}주 {lt['구분']} @ ${lt['가격']:,.2f}"))
        p = s["perf"]
        st.caption(f"백테스트(2011~, 세후): CAGR {p['cagr']:+.1f}% · MDD {p['mdd']:.1f}%  |  "
                   "주의: 종가 체결 전제 — 하루 늦게 체결하면 연평균 약 12%p 감소 · 2011~2026 자료로 고른 조합(과최적화 가능성)")
