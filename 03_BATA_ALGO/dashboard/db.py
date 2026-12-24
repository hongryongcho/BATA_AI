"""
로컬 SQLite CRUD 모듈 (accounts, trades, journal) — 외부 서비스 의존 없음
"""
from __future__ import annotations

import sqlite3
import uuid
from datetime import date
from pathlib import Path

import streamlit as st

DB_PATH = Path(__file__).parent / "data" / "dashboard.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  email TEXT PRIMARY KEY, password_hash TEXT NOT NULL,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS accounts (
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL,
  broker TEXT DEFAULT '', initial_cash REAL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(user_id, name));
CREATE TABLE IF NOT EXISTS trades (
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL, account_id TEXT,
  trade_date TEXT NOT NULL, ticker TEXT NOT NULL, action TEXT NOT NULL,
  shares REAL NOT NULL DEFAULT 0, price REAL NOT NULL, notes TEXT DEFAULT '',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS journal (
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL, entry_date TEXT NOT NULL,
  strategy TEXT DEFAULT '', resolution TEXT DEFAULT '',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(user_id, entry_date));
CREATE TABLE IF NOT EXISTS algo_runs (
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL, account_id TEXT,
  name TEXT NOT NULL, algo TEXT NOT NULL, start_date TEXT NOT NULL,
  capital REAL NOT NULL, tax INTEGER DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP, end_date TEXT);
"""


def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.executescript(_SCHEMA)
    if "end_date" not in [r["name"] for r in c.execute("PRAGMA table_info(algo_runs)")]:      # 종료일 칸이 없던 예전 DB
        try:
            c.execute("ALTER TABLE algo_runs ADD COLUMN end_date TEXT")
            c.commit()
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e):                 # 다른 접속이 먼저 추가한 경우만 무시
                raise
    return c


def _rows(sql: str, args: tuple = ()) -> list[dict]:
    with _conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def _exec(sql: str, args: tuple = ()) -> None:
    c = _conn()
    try:
        with c:
            c.execute(sql, args)
    finally:
        c.close()


def _id() -> str:
    return uuid.uuid4().hex


# ── 계좌 관리 ────────────────────────────────────────────────────

def get_accounts(user_id: str) -> list[dict]:
    try:
        return _rows("SELECT * FROM accounts WHERE user_id=? ORDER BY created_at, rowid", (user_id,))
    except Exception as e:
        st.error(f"계좌 조회 실패: {e}")
        return []


def upsert_account(user_id: str, name: str, broker: str = "",
                   initial_cash: float = 0.0,
                   account_id: str | None = None) -> bool:
    try:
        if account_id:
            _exec("UPDATE accounts SET name=?, broker=?, initial_cash=? WHERE id=?",
                  (name, broker, initial_cash, account_id))
        else:
            _exec("INSERT INTO accounts (id,user_id,name,broker,initial_cash) VALUES (?,?,?,?,?)",
                  (_id(), user_id, name, broker, initial_cash))
        return True
    except Exception as e:
        st.error(f"계좌 저장 실패: {e}")
        return False


def delete_account(account_id: str) -> bool:
    try:
        _exec("UPDATE trades SET account_id=NULL WHERE account_id=?", (account_id,))
        _exec("UPDATE algo_runs SET account_id=NULL WHERE account_id=?", (account_id,))
        _exec("DELETE FROM accounts WHERE id=?", (account_id,))
        return True
    except Exception as e:
        st.error(f"계좌 삭제 실패: {e}")
        return False


# ── 거래 내역 ────────────────────────────────────────────────────

def get_trades(user_id: str, account_id: str | None = None) -> list[dict]:
    """account_id 지정 시 해당 계좌 거래만 반환"""
    try:
        sql = "SELECT * FROM trades WHERE user_id=?"
        args: list = [user_id]
        if account_id:
            sql += " AND account_id=?"
            args.append(account_id)
        sql += " ORDER BY trade_date DESC, rowid DESC"
        return _rows(sql, tuple(args))
    except Exception as e:
        st.error(f"거래 조회 실패: {e}")
        return []


def add_trade(user_id: str, trade_date: date, ticker: str,
              action: str, shares: float, price: float,
              account_id: str | None = None,
              notes: str = "") -> bool:
    """BUY/SELL/DEPOSIT/WITHDRAWAL/TRANSFER 거래 저장.
    현금 거래(DEPOSIT/WITHDRAWAL/TRANSFER) 시 ticker='CASH', shares=0.
    """
    try:
        _exec("INSERT INTO trades (id,user_id,account_id,trade_date,ticker,action,shares,price,notes) "
              "VALUES (?,?,?,?,?,?,?,?,?)",
              (_id(), user_id, account_id, trade_date.isoformat(), ticker, action,
               shares, price, notes or ""))
        return True
    except Exception as e:
        st.error(f"거래 저장 실패: {e}")
        return False


def is_recent_duplicate(user_id: str, trade_date: date, ticker: str, action: str,
                        shares: float, price: float, account_id: str | None,
                        seconds: int = 10) -> bool:
    """같은 내용의 거래가 직전 N초 안에 이미 저장됐는지 (저장 버튼 연타 방지)"""
    try:
        r = _rows(
            "SELECT 1 FROM trades WHERE user_id=? AND COALESCE(account_id,'')=COALESCE(?,'') "
            "AND trade_date=? AND ticker=? AND action=? AND shares=? AND price=? "
            "AND created_at >= datetime('now', ?) LIMIT 1",
            (user_id, account_id, trade_date.isoformat(), ticker, action, shares, price,
             f"-{int(seconds)} seconds"))
        return bool(r)
    except Exception:
        return False


def delete_trades(user_id: str, trade_ids: list[str]) -> int:
    """본인 거래만 일괄 삭제. 삭제된 건수 반환"""
    if not trade_ids:
        return 0
    try:
        c = _conn()
        try:
            with c:
                q = ",".join("?" * len(trade_ids))
                cur = c.execute(f"DELETE FROM trades WHERE user_id=? AND id IN ({q})",
                                (user_id, *trade_ids))
                return cur.rowcount
        finally:
            c.close()
    except Exception as e:
        st.error(f"거래 삭제 실패: {e}")
        return 0


def delete_trade(trade_id: str) -> bool:
    try:
        _exec("DELETE FROM trades WHERE id=?", (trade_id,))
        return True
    except Exception as e:
        st.error(f"거래 삭제 실패: {e}")
        return False


# ── 알고리즘 운용 ────────────────────────────────────────────────

def get_algo_runs(user_id: str) -> list[dict]:
    try:
        return _rows("SELECT * FROM algo_runs WHERE user_id=? ORDER BY created_at, rowid", (user_id,))
    except Exception as e:
        st.error(f"알고리즘 운용 조회 실패: {e}")
        return []


def save_algo_run(user_id: str, name: str, algo: str, start_date: date, capital: float,
                  tax: bool = False, account_id: str | None = None, run_id: str | None = None,
                  end_date: date | None = None) -> str | None:
    """새로 저장하거나(run_id 없음) 본인 기록을 수정. 저장된 id 반환"""
    end = end_date.isoformat() if end_date else None
    try:
        if run_id:
            _exec("UPDATE algo_runs SET name=?, algo=?, start_date=?, capital=?, tax=?, account_id=?, end_date=? "
                  "WHERE id=? AND user_id=?",
                  (name, algo, start_date.isoformat(), capital, int(tax), account_id, end, run_id, user_id))
            return run_id
        rid = _id()
        _exec("INSERT INTO algo_runs (id,user_id,account_id,name,algo,start_date,capital,tax,end_date) VALUES (?,?,?,?,?,?,?,?,?)",
              (rid, user_id, account_id, name, algo, start_date.isoformat(), capital, int(tax), end))
        return rid
    except Exception as e:
        st.error(f"알고리즘 운용 저장 실패: {e}")
        return None


def set_algo_run_end(user_id: str, run_id: str, end_date: date | None) -> bool:
    """종료일 지정 (None 이면 종료 취소)"""
    try:
        _exec("UPDATE algo_runs SET end_date=? WHERE id=? AND user_id=?",
              (end_date.isoformat() if end_date else None, run_id, user_id))
        return True
    except Exception as e:
        st.error(f"종료일 저장 실패: {e}")
        return False


def delete_algo_run(user_id: str, run_id: str) -> bool:
    try:
        _exec("DELETE FROM algo_runs WHERE id=? AND user_id=?", (run_id, user_id))
        return True
    except Exception as e:
        st.error(f"알고리즘 운용 삭제 실패: {e}")
        return False


# ── 투자 일지 ────────────────────────────────────────────────────

def get_journal(user_id: str, limit: int = 30) -> list[dict]:
    try:
        return _rows("SELECT * FROM journal WHERE user_id=? ORDER BY entry_date DESC LIMIT ?",
                     (user_id, limit))
    except Exception as e:
        st.error(f"일지 조회 실패: {e}")
        return []


def upsert_journal(user_id: str, entry_date: date,
                   strategy: str, resolution: str) -> bool:
    try:
        _exec("INSERT INTO journal (id,user_id,entry_date,strategy,resolution) VALUES (?,?,?,?,?) "
              "ON CONFLICT(user_id,entry_date) DO UPDATE SET strategy=excluded.strategy, "
              "resolution=excluded.resolution, updated_at=CURRENT_TIMESTAMP",
              (_id(), user_id, entry_date.isoformat(), strategy, resolution))
        return True
    except Exception as e:
        st.error(f"일지 저장 실패: {e}")
        return False


def get_journal_by_date(user_id: str, entry_date: date) -> dict | None:
    try:
        r = _rows("SELECT * FROM journal WHERE user_id=? AND entry_date=?",
                  (user_id, entry_date.isoformat()))
        return r[0] if r else None
    except Exception:
        return None


# ── 로그인 사용자 ────────────────────────────────────────────────

def list_users() -> list[dict]:
    return _rows("SELECT email, created_at FROM users ORDER BY created_at, rowid")


def get_user_hash(email: str) -> str | None:
    r = _rows("SELECT password_hash FROM users WHERE email=?", (email.strip().lower(),))
    return r[0]["password_hash"] if r else None


def set_user(email: str, password_hash: str) -> None:
    """사용자 추가 또는 비밀번호 해시 갱신"""
    _exec("INSERT INTO users (email,password_hash) VALUES (?,?) "
          "ON CONFLICT(email) DO UPDATE SET password_hash=excluded.password_hash",
          (email.strip().lower(), password_hash))


def delete_user(email: str) -> None:
    _exec("DELETE FROM users WHERE email=?", (email.strip().lower(),))


def rename_user(old: str, new: str) -> None:
    """이메일 변경. 거래/일지/계좌 데이터(user_id)도 함께 이전한다."""
    old, new = old.strip().lower(), new.strip().lower()
    c = _conn()
    try:
        with c:
            c.execute("UPDATE users SET email=? WHERE email=?", (new, old))
            for t in ("accounts", "trades", "journal"):
                c.execute(f"UPDATE {t} SET user_id=? WHERE user_id=?",
                          ("local-" + new, "local-" + old))
    finally:
        c.close()
