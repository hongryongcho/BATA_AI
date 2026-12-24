"""
매매 입력 탭 > 알고리즘으로 시작 — 매매법·시작일·시작 금액을 넣으면
다음 장에 할 일, 그다음 장 대응, 수익률, 잔고 변화를 보여준다. (계산: algo_run.py)
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

sys.path.insert(0, str(Path(__file__).parent.parent))
import algo_run as ar
from db import get_accounts, get_algo_runs, save_algo_run, set_algo_run_end, delete_algo_run

COL = {"현금": "#64748b", "TQQQ": "#ef4444", "SOXL": "#a855f7", "GLD": "#eab308", "BIL": "#14b8a6", "IEF": "#0ea5e9", "SCHD": "#84cc16"}   # 오늘의 신호 막대와 같은 색
UP, DN = "#22c55e", "#ef4444"


# ── 데이터 ───────────────────────────────────────────────────────
@st.cache_data(ttl=900, show_spinner=False)
def _market():
    """(종가, 배당) — 분할만 반영한 실제 가격. 마감되지 않은 오늘 값은 뺀다."""
    import yfinance as yf
    import bata_algo as ba
    raw = yf.download(ar.TICKERS, start="2009-01-01", auto_adjust=False, actions=True, progress=False, group_by="column")
    if raw is None or raw.empty:
        raise RuntimeError("시세를 받지 못했습니다")
    close, div = raw["Close"][ar.TICKERS].copy(), raw["Dividends"][ar.TICKERS].fillna(0.0).copy()
    for x in (close, div):
        x.index = pd.to_datetime(x.index).tz_localize(None).normalize()
    close = ba.fill_close_from_intraday(close, ar.TICKERS)
    close = close[close.index <= pd.Timestamp(ar.last_closed_session())].dropna(how="all")
    if close.dropna().empty:
        raise RuntimeError("시세를 받지 못했습니다")
    return close, div


@st.cache_data(ttl=3600, show_spinner=False)
def _fng():
    """공포·탐욕 지수 — 백테스트 뷰어와 같은 자료: 2011년부터의 CNN 기록(fear_greed_hist.csv) + CNN 최근 값.
    cache/fng 는 한국 날짜로 적힌 값이 섞여 있어, CNN 에서 받지 못한 날짜를 채울 때만 쓴다."""
    parts = [pd.read_csv(Path(__file__).resolve().parent.parent / "fear_greed_hist.csv", index_col=0, parse_dates=True)["score"]]
    try:
        import fear_greed_history as fh
        old = fh._load_cache()
        if old is not None:
            parts.append(old[(old.index > parts[0].index[-1]) & (old.index.dayofweek < 5)].astype(float))
        new = fh._fetch_cnn(start="2021-01-01")
        if new is not None and len(new):
            parts.append(new.astype(float))
    except Exception:
        pass
    s = pd.concat(parts)
    return s[~s.index.duplicated(keep="last")].sort_index()


@st.cache_data(ttl=900, show_spinner=False)
def _signals(key: str) -> ar.Signals:
    return ar.build_signals(key, _market()[0], _fng() if key.startswith("rsi2") else None)


def _run(r: dict) -> ar.Run:
    close, div = _market()
    return ar.start_run(_signals(r["algo"]), close, div, r["start_date"], float(r["capital"]), tax=bool(r["tax"]), end=r.get("end_date"))


# ── 표시 도우미 ──────────────────────────────────────────────────
def _usd(v: float) -> str:
    return f"{'-' if v < 0 else ''}&#36;{abs(v):,.0f}"


def _end_color(x: ar.Run) -> str:
    return {"익절": UP, "손절": DN}.get(x.result, "#94a3b8")


def _end_problem(start: date, end: date | None) -> str:
    """종료일이 시작일보다 늦지 않으면 안내 문장"""
    if end and ar.session_on_or_before(end) <= ar.session_on_or_after(start):
        return f"종료일은 시작일({ar.session_on_or_after(start)})보다 뒤의 거래일이어야 합니다."
    return ""


def _save_end(user: dict, r: dict, end: date | None):
    """빠른 종료·종료 취소. 수정 칸에 남은 예전 종료일이 다시 저장되지 않게 입력 상태도 지운다"""
    if set_algo_run_end(user["id"], r["id"], end):
        for k in ("hasend", "end"):
            st.session_state.pop(f"ar_{k}_{r['id']}", None)
        st.rerun()


def _ord_html(orders) -> str:
    if not orders:
        return "<span style='opacity:.6'>매매 없음</span>"
    return " · ".join(f"{o.ticker} <b style='color:{UP if o.side == '매수' else DN}'>{o.qty:,}주 {o.side}</b>" for o in orders)


def _bar(run: ar.Run) -> str:
    parts = [("현금", f"현금 {_usd(run.cash)}", max(run.cash, 0.0))]
    parts += [(t, f"{t} {q:,}주", q * run.px[t]) for t, q in run.shares.items()]
    tot = sum(v for *_, v in parts) or 1.0
    lab = "".join(f"<span><span style='color:{COL[n]}'>●</span> {t}</span>" for n, t, _ in parts)
    seg = "".join(f"<div style='width:{v / tot * 100:.1f}%;background:{COL[n]};color:#fff;font-size:.75em;text-align:center;"
                  f"line-height:20px;overflow:hidden'>{f'{v / tot * 100:.0f}%' if v / tot >= .08 else ''}</div>" for n, _, v in parts if v > 0)
    return (f"<div style='display:flex;gap:18px;flex-wrap:wrap;font-size:.9em'>{lab}</div>"
            f"<div style='display:flex;height:20px;border-radius:5px;overflow:hidden;margin:4px 0 10px'>{seg}</div>")


def _plan_html(p: ar.Plan, a: ar.Algo, flat_label: str) -> str:
    ups = [x for x in p.lines if x.side == "up"]
    dns = [x for x in p.lines if x.side != "up"]
    body = ""
    for x in ups + [None] + dns:
        if x is None:
            body += (f"<tr style='background:rgba(128,128,128,.13)'><td>{flat_label}</td><td>{p.state}</td><td>{_ord_html(p.orders)}</td></tr>")
            continue
        c, w = (UP, "이상") if x.side == "up" else (DN, "이하")
        w = "이면" if a.exact else w
        ref = f"<br><small style='opacity:.65'>{x.ref.replace('$', '&#36;')}</small>" if x.ref else ""
        body += (f"<tr><td><b>&#36;{x.price:,.2f}</b> {w} <span style='color:{c}'>{x.chg * 100:+.1f}%</span>{ref}</td>"
                 f"<td>{x.text}</td><td>{_ord_html(x.orders)}</td></tr>")
    css = ("<style>.ar{width:100%;border-collapse:collapse;font-size:.88rem}.ar th{font-weight:500;opacity:.6;text-align:left;"
           "padding:3px 6px;font-size:.78rem}.ar td{padding:6px;border-top:1px solid rgba(128,128,128,.2);vertical-align:top}</style>")
    return css + f"<table class='ar'><tr><th>{a.lev} 종가</th><th>신호</th><th>할 일</th></tr>{body}</table>"


def _chart(run: ar.Run, key: str):
    h = run.hist
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**평가금액**")
        f = go.Figure()
        f.add_trace(go.Scatter(x=h.index, y=h["hold"], name=f"{run.algo.lev} 그냥 보유", line=dict(width=1.5, color="#94a3b8", dash="dot")))
        f.add_trace(go.Scatter(x=h.index, y=h["equity"], name="이 알고리즘", line=dict(width=2.5, color="#3b82f6"),
                               mode="lines+markers" if len(h) < 15 else "lines"))
        f.add_hline(y=run.capital, line=dict(width=1, color="rgba(128,128,128,.5)"))
        f.update_yaxes(tickprefix="$", tickformat=",.0f")
        f.update_xaxes(tickformat="%y/%m/%d", nticks=6)
        f.update_layout(height=300, margin=dict(l=0, r=0, t=10, b=0), hovermode="x unified", legend=dict(orientation="h", y=-0.15))
        st.plotly_chart(f, use_container_width=True, key=f"ar_eq_{key}", config={"displayModeBar": False})
    with c2:
        st.markdown("**잔고 구성 변화**")
        f = go.Figure()
        for n, col in [("현금", "cash")] + [(t, t) for t in run.algo.assets]:
            f.add_trace(go.Scatter(x=h.index, y=h[col].clip(lower=0), name=n, stackgroup="a", line=dict(width=0.5, color=COL[n]),
                                   fillcolor=COL[n], hovertemplate="$%{y:,.0f}"))
        f.update_yaxes(tickprefix="$", tickformat=",.0f")
        f.update_xaxes(tickformat="%y/%m/%d", nticks=6)
        f.update_layout(height=300, margin=dict(l=0, r=0, t=10, b=0), hovermode="x unified", legend=dict(orientation="h", y=-0.15))
        st.plotly_chart(f, use_container_width=True, key=f"ar_mix_{key}", config={"displayModeBar": False})


# ── 입력 ─────────────────────────────────────────────────────────
def _form(user: dict, accounts: list[dict], cur: dict | None = None):
    """새로 시작 / 수정 공용"""
    k = cur["id"] if cur else "new"
    M = ar.methods()
    names, now = list(M), ar.ALGOS[cur["algo"]] if cur else None
    c1, c2 = st.columns([3, 2])
    method = c1.selectbox("매매법", names, index=names.index(now.method) if now else 0, key=f"ar_algo_{k}")
    opts = M[method]
    if len(opts) > 1:
        levs = [a.lev for a in opts]
        lev = c2.radio("종목", levs, index=levs.index(now.lev) if now and now.method == method else 0, horizontal=True,
                       key=f"ar_lev_{k}_{method}")
        algo = opts[levs.index(lev)].key
    else:
        algo = opts[0].key
        c2.markdown(f"<small>종목</small><br><b>{' + '.join(t for t in opts[0].assets if t in ('TQQQ', 'SOXL'))}</b>", unsafe_allow_html=True)
    st.caption(ar.ALGOS[algo].desc)
    c1, c2 = st.columns(2)
    dflt = date.fromisoformat(cur["start_date"]) if cur else ar.next_session(ar.last_closed_session())
    start = c1.date_input("시작일 (미국 날짜)", value=dflt, min_value=date(2011, 1, 3), key=f"ar_start_{k}",
                          help="이날 종가에 처음 삽니다. 지난 날짜를 넣으면 그날부터 지금까지 굴린 결과가 나옵니다.")
    cap = c2.number_input("시작 금액 ($)", min_value=0.0, value=float(cur["capital"]) if cur else 10000.0, step=1000.0,
                          format="%.0f", key=f"ar_cap_{k}")
    has_end = c1.checkbox("종료일 정하기", value=bool(cur and cur.get("end_date")), key=f"ar_hasend_{k}",
                          help="종료일 종가에 모두 팔아 현금으로 바꾸고 세후 수익률을 확정합니다. 비워 두면 계속 운용합니다.")
    end = c2.date_input("종료일 (미국 날짜)", value=date.fromisoformat(cur["end_date"]) if cur and cur.get("end_date") else ar.last_closed_session(),
                        min_value=date(2011, 1, 4), key=f"ar_end_{k}") if has_end else None
    c3, c4 = st.columns(2)
    name = c3.text_input("이름 (선택)", value=cur["name"] if cur else "", placeholder="예: 키움 실험 1", key=f"ar_name_{k}")
    ids = [None] + [a["id"] for a in accounts]
    nm = {None: "(연결 안 함)", **{a["id"]: a["name"] for a in accounts}}
    acc = c4.selectbox("계좌 (선택)", ids, format_func=lambda x: nm[x], key=f"ar_acc_{k}",
                       index=ids.index(cur["account_id"]) if cur and cur.get("account_id") in ids else 0)
    tax = st.checkbox("양도세 22%를 다음 해 첫 거래일에 뺀 금액으로 보기", value=bool(cur["tax"]) if cur else False, key=f"ar_tax_{k}",
                      help="끄면 증권사 계좌 잔고처럼 세금을 빼지 않은 금액으로 보여줍니다.")
    if st.button("수정 저장" if cur else "이 알고리즘으로 시작", type="primary", use_container_width=True, key=f"ar_go_{k}"):
        if cap < 100:
            st.error("시작 금액을 $100 이상으로 입력하세요.")
            return
        if _end_problem(start, end):
            st.error(_end_problem(start, end))
            return
        s = ar.session_on_or_after(start)
        rid = save_algo_run(user["id"], name.strip() or f"{ar.ALGOS[algo].name} {ar.ALGOS[algo].lev} {s:%m/%d}", algo, start, cap, tax, acc,
                            cur["id"] if cur else None, end)
        if rid:
            if not cur:
                st.session_state["ar_pick"] = rid
            st.rerun()


# ── 화면 ─────────────────────────────────────────────────────────
def render(user: dict):
    st.caption("매매법과 시작일, 시작 금액만 정하면 그날부터의 할 일과 수익률을 알려줍니다. 여러 개를 따로 시작해 비교할 수 있습니다.")
    accounts, runs = get_accounts(user["id"]), get_algo_runs(user["id"])
    with st.expander("➕ 새로 시작하기", expanded=not runs):
        _form(user, accounts)
    if not runs:
        return
    try:
        with st.spinner("계산 중..."):
            res = {r["id"]: _run(r) for r in runs}
    except Exception as e:
        st.error(f"시세를 불러오지 못해 계산하지 못했습니다: {e}")
        return
    msg = ar.stale_text(next(iter(res.values())).data_date)
    if msg:
        st.warning(msg)

    runs = sorted(runs, key=lambda r: res[r["id"]].ended)            # 운용 중 먼저, 종료는 아래
    if len(runs) > 1:
        n = sum(x.ended for x in res.values())
        st.markdown("#### 알고리즘 운용 목록")
        st.caption(f"운용 중 {len(runs) - n}개 · 종료 {n}개" + (" — 색칠한 줄은 종료된 운용이고, 금액과 수익률은 세후 확정값입니다." if n else ""))
        colors = [_end_color(res[r["id"]]) if res[r["id"]].ended else "" for r in runs]
        st.dataframe(pd.DataFrame([{
            "이름": r["name"], "상태": x.status, "매매법": x.algo.label, "시작일": x.start.isoformat(),
            "종료일": x.end.isoformat() if x.end else "", "시작 금액": x.capital, "평가금액": x.equity,
            "수익률(%)": x.ret * 100 if x.started else None, "최대 낙폭(%)": x.mdd * 100 if x.started else None,
            "다음 장": f"{ar.day_text(x.plans[0].date)} {ar.orders_text(x.plans[0].orders)}" if x.plans else "종료"}
            for r, x in ((r, res[r["id"]]) for r in runs)]).style.format(
                {"시작 금액": "${:,.0f}", "평가금액": "${:,.0f}", "수익률(%)": "{:+.1f}", "최대 낙폭(%)": "{:.1f}"}, na_rep="시작 전")
            .apply(lambda row: [f"background-color:{colors[row.name]}2e" if colors[row.name] else ""] * len(row), axis=1)
            .map(lambda v: f"color:{UP};font-weight:700" if v == "익절 종료" else f"color:{DN};font-weight:700" if v == "손절 종료" else "", subset=["상태"]),
            hide_index=True, width="stretch")
    ids = [r["id"] for r in runs]
    if st.session_state.get("ar_pick") not in ids:
        st.session_state["ar_pick"] = next((i for i in reversed(ids) if not res[i].ended), ids[-1])
    names = {r["id"]: (f"[{res[r['id']].status}] " if res[r["id"]].end else "") + f"{r['name']} · {res[r['id']].algo.label}" for r in runs}
    pick = st.selectbox("자세히 볼 알고리즘", ids, format_func=lambda i: names[i], key="ar_pick") if len(runs) > 1 else ids[0]
    _detail(user, accounts, next(r for r in runs if r["id"] == pick), res[pick])


def _plan_next(x: ar.Run, p: ar.Plan):
    with st.container(border=True):
        st.markdown(f"#### 📌 {'시작하는 날' if not x.started else '다음 장'} {ar.day_text(p.date)} — 할 일")
        st.caption(p.when)
        st.markdown("\n".join(f"{i}. {t.replace('$', chr(92) + '$')}" for i, t in enumerate(ar.todo(x), 1)))
        st.markdown(_plan_html(p, x.algo, f"<b>지금 가격</b> <small>({x.algo.lev} &#36;{x.px[x.algo.lev]:,.2f})</small>"), unsafe_allow_html=True)
        for n in p.notes:
            st.caption(n)


def _plan_after(x: ar.Run, q: ar.Plan):
    with st.expander(f"🔭 그다음 장 {ar.day_text(q.date)} — 대응", expanded=not x.started):
        st.caption(f"{q.when}  \n앞 장이 지금 가격 그대로 끝났다고 볼 때의 예상입니다. 앞 장이 마감되면 실제 종가로 다시 계산합니다.")
        st.markdown(_plan_html(q, x.algo, "<b>가격 그대로</b>"), unsafe_allow_html=True)
        for n in q.notes:
            st.caption(n)


def _ended(x: ar.Run):
    """종료된 운용: 색 띠 + 세후 확정 수익률"""
    c, pl = _end_color(x), x.equity - x.capital
    st.markdown(f"<div style='border-left:6px solid {c};background:{c}22;border-radius:8px;padding:12px 16px;margin:4px 0 12px'>"
                f"<b style='color:{c};font-size:1.15em'>🏁 {x.result} 종료</b> &nbsp; {x.end} 종가에 모두 현금으로 바꿨습니다 · "
                f"{(x.end - x.start).days:,}일 운용<br><span style='font-size:1.5em;font-weight:700;color:{c}'>{x.ret * 100:+.2f}%</span> "
                f"&nbsp;확정 수익률 (세후)</div>", unsafe_allow_html=True)
    m = st.columns(4)
    m[0].metric("최종 금액 (세후)", f"${x.equity:,.0f}", f"{'+' if pl >= 0 else '-'}${abs(pl):,.0f}")
    m[1].metric("뺀 양도세 합계", f"${x.tax_paid:,.0f}", f"종료 정산 ${x.end_tax:,.0f}", delta_color="off")
    m[2].metric(f"{x.algo.lev} 그냥 보유 (세후)", f"{x.hold_ret * 100:+.2f}%", f"{(x.ret - x.hold_ret) * 100:+.1f}%p 차이")
    m[3].metric("최대 낙폭", f"{x.mdd * 100:.1f}%")
    st.caption("양도세는 해마다 실현이익의 22%로 단순 계산했습니다 (기본공제 미반영). 그래프는 종료 정산 세금을 빼기 전 금액입니다.")


def _detail(user, accounts, r: dict, x: ar.Run):
    st.divider()
    acc = next((a["name"] for a in accounts if a["id"] == r.get("account_id")), "")
    st.markdown(f"### {r['name']}")
    st.caption(f"{x.algo.label} · {x.start} 종가 시작 · 시작 금액 ${x.capital:,.0f}" + (f" · 계좌 {acc}" if acc else "")
               + (f" · {x.end} 종가 종료" if x.ended else f" · {x.end} 종료 예정" if x.end else "")
               + (" · 세후" if r["tax"] or x.ended else " · 세금 빼기 전"))
    if x.ended:
        _ended(x)
    elif x.started:
        m = st.columns(4)
        m[0].metric("평가금액", f"${x.equity:,.0f}", f"{x.day_ret * 100:+.2f}% (전일 대비)")
        m[1].metric("시작 후 수익률", f"{x.ret * 100:+.2f}%", f"{'+' if x.equity >= x.capital else '-'}${abs(x.equity - x.capital):,.0f}")
        m[2].metric(f"{x.algo.lev} 그냥 보유", f"{x.hold_ret * 100:+.2f}%", f"{(x.ret - x.hold_ret) * 100:+.1f}%p 차이")
        m[3].metric("최대 낙폭", f"{x.mdd * 100:.1f}%")
        st.markdown(_bar(x), unsafe_allow_html=True)
    for i, p in enumerate(x.plans):
        (_plan_next if i == 0 else _plan_after)(x, p)
    if x.started:
        _chart(x, r["id"])
        with st.expander(f"🧾 매매 내역 ({len(x.trades):,}건)"):
            t = pd.DataFrame(x.trades)
            if len(t):
                t = t.iloc[::-1].assign(date=lambda d: d["date"].dt.date)
                t.columns = ["날짜", "구분", "종목", "수량", "가격", "금액", "실현손익", "사유"]
                st.dataframe(t.style.format({"수량": "{:,.0f}", "가격": "${:,.2f}", "금액": "${:,.0f}", "실현손익": "{:+,.0f}"}),
                             hide_index=True, width="stretch")
            else:
                st.caption("아직 매매가 없습니다. 매수 신호를 기다리는 중입니다.")
        if not x.ended and not r["tax"] and x.realized_year > 0:
            st.caption(f"올해 실현이익 ${x.realized_year:,.0f} — 양도세 22%를 단순 계산하면 약 ${x.realized_year * ar.TAX_RATE:,.0f}입니다 (기본공제 미반영).")
    st.caption("종가에 규칙대로 체결했다고 보고 계산한 값이라 실제 계좌와는 조금 다를 수 있습니다. 투자 권유가 아닙니다.")
    c0, c1, c2 = st.columns(3)
    with c0.expander("🏁 운용 종료" if not x.end else "↩️ 종료 취소"):
        if x.end:
            st.caption("종료일을 지우고 매매법대로 계속 운용한 것으로 다시 계산합니다.")
            if st.button("종료 취소하고 계속 운용", key=f"ar_reopen_{r['id']}"):
                _save_end(user, r, None)
        else:
            st.caption("이날 종가에 모두 팔아 현금으로 바꾸고(익절·손절) 세후 수익률을 확정합니다. 앞날을 넣으면 그날 종료됩니다.")
            d = st.date_input("종료일 (미국 날짜)", value=max(ar.last_closed_session(), ar.next_session(x.start)),
                              min_value=ar.next_session(x.start), key=f"ar_stop_{r['id']}")
            if st.button("이 날짜로 종료", type="primary", key=f"ar_stopgo_{r['id']}"):
                if _end_problem(x.start, d):
                    st.error(_end_problem(x.start, d))
                else:
                    _save_end(user, r, d)
    with c1.expander("✏️ 수정"):
        _form(user, accounts, r)
    with c2.expander("🗑️ 삭제"):
        st.caption("이 운용 기록만 지웁니다. 계좌와 거래 내역은 그대로입니다.")
        if st.button("이 운용 기록 삭제", key=f"ar_del_{r['id']}"):
            if delete_algo_run(user["id"], r["id"]):
                st.session_state.pop("ar_pick", None)
                st.rerun()
