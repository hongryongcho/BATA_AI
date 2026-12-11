"""
로컬 인증 모듈 (외부 서비스 의존 없음)

계정은 로컬 SQLite(users 테이블)에 저장되며 관리자 탭에서 관리한다.
최초 1회에 한해 .env 의 AUTH_EMAIL / AUTH_PASSWORD_HASH 로 초기 계정을 만든다.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import sys
from pathlib import Path

import streamlit as st

_PARENT = Path(__file__).parent.parent
if str(_PARENT) not in sys.path:
    sys.path.insert(0, str(_PARENT))

from _env_loader import load_env_config

_ITER = 200_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITER)
    return f"pbkdf2_sha256${_ITER}${salt.hex()}${dk.hex()}"


def _verify(password: str, stored: str) -> bool:
    try:
        _, it, salt, h = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(it))
        return hmac.compare_digest(dk.hex(), h)
    except Exception:
        return False


def _seed_from_env() -> None:
    """users 테이블이 비어 있으면 .env 의 AUTH_EMAIL/AUTH_PASSWORD_HASH 로 초기 계정 생성"""
    import db
    if db.list_users():
        return
    env = load_env_config()
    if env.get("AUTH_EMAIL") and env.get("AUTH_PASSWORD_HASH"):
        db.set_user(env["AUTH_EMAIL"], env["AUTH_PASSWORD_HASH"])


def is_auth_configured() -> bool:
    import db
    _seed_from_env()
    return bool(db.list_users())


def login(email: str, password: str) -> tuple[bool, str]:
    """로그인. (성공여부, 에러메시지) 반환"""
    import db
    _seed_from_env()
    email = email.strip().lower()
    stored = db.get_user_hash(email)
    # 계정이 없어도 동일한 해시 연산을 수행해 타이밍 차이를 줄임
    ok_pw = _verify(password, stored or hash_password("x"))
    if stored and ok_pw:
        st.session_state["user"] = {"id": "local-" + email, "email": email}
        return True, ""
    return False, "이메일 또는 비밀번호가 올바르지 않습니다."


def logout():
    st.session_state.pop("user", None)
    st.session_state.pop("access_token", None)


def get_current_user() -> dict | None:
    return st.session_state.get("user")


def is_logged_in() -> bool:
    return "user" in st.session_state


def render_login_form():
    """로그인 폼 렌더링. 로그인 성공 시 True 반환"""
    if not is_auth_configured():
        st.warning("⚠️ 로그인 계정이 설정되지 않았습니다.")
        st.code("python3 dashboard/set_password.py", language="bash")
        return False

    with st.form("login_form"):
        st.subheader("로그인")
        email = st.text_input("이메일")
        password = st.text_input("비밀번호", type="password")
        submitted = st.form_submit_button("로그인", use_container_width=True)

    if submitted:
        if not email or not password:
            st.error("이메일과 비밀번호를 입력하세요.")
            return False
        ok, msg = login(email, password)
        if ok:
            st.success("로그인 성공!")
            st.rerun()
            return True
        st.error(msg)
    return False
