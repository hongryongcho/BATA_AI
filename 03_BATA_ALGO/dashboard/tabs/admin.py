"""
관리자 탭 — 누적 접속/로그인 현황 (hongryong.cho@gmail.com 전용)
"""
from __future__ import annotations

import pandas as pd
import streamlit as st
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from auth import get_current_user, hash_password
import db
from session_tracker import get_stats, is_admin, ADMIN_EMAIL


def render():
    user = get_current_user()
    if user is None or not is_admin(user.get("email")):
        st.info("이 탭은 관리자만 접근할 수 있습니다.")
        return

    st.subheader("👑 관리자 — 접속 현황")

    if st.button("🔄 새로고침", key="admin_refresh"):
        st.rerun()

    stats = get_stats()

    # ── 누적 핵심 지표 ────────────────────────────────────────────
    c1, c2, c3 = st.columns(3)
    with c1:
        st.metric("누적 접속 횟수", f"{stats['total_visits']:,}회",
                  help="새 브라우저 탭/창으로 앱을 열 때마다 1회 카운트")
    with c2:
        st.metric("누적 로그인 횟수", f"{stats['total_logins']:,}회",
                  help="로그인 버튼을 눌러 인증 성공한 횟수")
    with c3:
        st.metric("누적 유저 수", f"{stats['unique_user_count']:,}명",
                  help="지금까지 로그인한 고유 이메일 수")

    st.divider()

    # ── 유저별 마지막 로그인 ──────────────────────────────────────
    st.markdown("**유저별 마지막 로그인**")
    if stats["last_by_user"]:
        user_rows = []
        for email, ts in sorted(stats["last_by_user"].items(),
                                key=lambda x: x[1], reverse=True):
            user_rows.append({"이메일": email, "마지막 로그인": ts})
        udf = pd.DataFrame(user_rows)
        st.dataframe(udf, hide_index=True, width="stretch")
    else:
        st.info("아직 로그인 기록이 없습니다.")

    st.divider()

    # ── 로그인 이력 (최근 100건) ──────────────────────────────────
    st.markdown("**로그인 이력 (최신순)**")
    events = stats["login_events"][:100]
    if events:
        edf = pd.DataFrame(events).rename(columns={
            "email": "이메일",
            "timestamp": "로그인 시각",
        })
        st.dataframe(edf, hide_index=True, width="stretch", height=380)
    else:
        st.info("로그인 이력이 없습니다.")

    st.divider()
    _render_user_mgmt()

    st.caption(f"관리자: {ADMIN_EMAIL}  |  데이터 저장: visit_stats.json")


def _render_user_mgmt():
    st.markdown("**👥 접속 계정 관리**")
    users = db.list_users()
    if users:
        udf = pd.DataFrame(users).rename(columns={"email": "이메일", "created_at": "생성일"})
        st.dataframe(udf, hide_index=True, width="stretch")
    emails = [u["email"] for u in users]

    c1, c2 = st.columns(2)
    with c1:
        with st.form("add_user_form", clear_on_submit=True):
            st.caption("계정 추가")
            new_email = st.text_input("이메일", key="new_user_email")
            new_pw = st.text_input("비밀번호", type="password", key="new_user_pw")
            if st.form_submit_button("추가", use_container_width=True):
                e = new_email.strip().lower()
                if "@" not in e or not new_pw:
                    st.error("이메일 형식과 비밀번호를 확인하세요.")
                elif e in emails:
                    st.error("이미 존재하는 계정입니다. 오른쪽에서 비밀번호를 변경하세요.")
                elif len(new_pw) < 4:
                    st.error("비밀번호는 4자 이상이어야 합니다.")
                else:
                    db.set_user(e, hash_password(new_pw))
                    st.success(f"{e} 추가됨")
                    st.rerun()
    with c2:
        with st.form("chg_pw_form", clear_on_submit=True):
            st.caption("비밀번호 변경")
            target = st.selectbox("계정", emails, key="chg_pw_target")
            pw = st.text_input("새 비밀번호", type="password", key="chg_pw_new")
            if st.form_submit_button("변경", use_container_width=True):
                if not target or len(pw) < 4:
                    st.error("새 비밀번호는 4자 이상이어야 합니다.")
                else:
                    db.set_user(target, hash_password(pw))
                    st.success(f"{target} 비밀번호 변경됨")

    others = [e for e in emails if e != ADMIN_EMAIL]
    if others:
        with st.form("rename_user_form", clear_on_submit=True):
            st.caption("이메일(아이디) 변경 — 거래/일지/계좌 데이터도 함께 이전됩니다 (관리자 계정 제외)")
            r_old = st.selectbox("변경할 계정", others, key="rename_old")
            r_new = st.text_input("새 이메일", key="rename_new")
            if st.form_submit_button("변경", use_container_width=True):
                n = r_new.strip().lower()
                if "@" not in n:
                    st.error("이메일 형식을 확인하세요.")
                elif n in emails:
                    st.error("이미 존재하는 이메일입니다.")
                else:
                    db.rename_user(r_old, n)
                    st.success(f"{r_old} → {n}")
                    st.rerun()

    if others:
        with st.form("del_user_form"):
            st.caption("계정 삭제 (관리자 계정은 삭제 불가)")
            d = st.selectbox("삭제할 계정", others, key="del_user_target")
            if st.form_submit_button("삭제"):
                db.delete_user(d)
                st.success(f"{d} 삭제됨")
                st.rerun()
