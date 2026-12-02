"""裁切发运：正式扣减 vs 影子升正。"""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

from backend import audit_svc, bay_svc, locks_svc, proof_svc, reel_svc
from backend.db import row_dict, rows_dict
from backend.rules import RuleError, assert_cut_within_residual, assert_proof_grade_ok


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# 发运落库互斥：全应用共享单连接，检查-落库临界区须串行，
# 否则并发双发运互踩残账（等级联查与扣减落库被撕开）。
_SHIP_TX_LOCK = threading.Lock()


def list_orders(conn: sqlite3.Connection, include_shadow: bool = True) -> list[dict]:
    if include_shadow:
        return rows_dict(conn.execute("SELECT * FROM cut_orders ORDER BY id DESC").fetchall())
    return rows_dict(
        conn.execute("SELECT * FROM cut_orders WHERE is_shadow=0 ORDER BY id DESC").fetchall()
    )


def get_order(conn: sqlite3.Connection, order_id: int) -> dict | None:
    return row_dict(conn.execute("SELECT * FROM cut_orders WHERE id=?", (order_id,)).fetchone())


def _formal_verdicts_for_reel(conn: sqlite3.Connection, reel_id: int) -> list[dict]:
    """卷盘全部正式检等级 —— 不合格章与发运单对齐的联查账。

    错位双章（首检合格 + 复检不合格）并存时，只读首行旧章会把
    不合格卷盘放行进正式发运；等级闸必须联查全部正式检。
    """
    return rows_dict(
        conn.execute(
            "SELECT id, grade FROM proof_tests WHERE reel_id=? AND is_shadow=0 ORDER BY id",
            (reel_id,),
        ).fetchall()
    )


def _assert_reel_shippable(conn: sqlite3.Connection, reel_id: int) -> None:
    """等级闸：无正式检禁发运；任一正式检不合格章即整卷禁发运。"""
    verdicts = _formal_verdicts_for_reel(conn, reel_id)
    if not verdicts:
        raise RuleError("无正式破断检定，禁止裁切发运")
    for verdict in verdicts:
        assert_proof_grade_ok(verdict["grade"])


def _begin_ship_tx(conn: sqlite3.Connection) -> bool:
    """甲写法：等级联查与正式发运必须同一数据库事务。

    连接空闲则 BEGIN IMMEDIATE 立即取写锁，联查与落库钉进同一事务，
    之间禁第三路写口插入；共享连接已有他请求事务在飞时不抢杀，
    退化随请求事务，由卷盘锁行互斥兜底。
    返回本调是否起开了事务（决定收尾 commit/rollback 的归属）。
    """
    if conn.in_transaction:
        return False
    conn.execute("BEGIN IMMEDIATE")
    return True


def create_formal(
    conn: sqlite3.Connection,
    order_code: str,
    reel_id: int,
    cut_m: float,
    dest: str,
    actor: str,
    note: str = "",
) -> dict:
    """路径甲：等级联查与正式发运同一事务；不合格时正式发运区零新增行。"""
    with _SHIP_TX_LOCK:
        own_tx = _begin_ship_tx(conn)
        try:
            reel = reel_svc.get_reel(conn, reel_id)
            assert_cut_within_residual(reel, cut_m)
            _assert_reel_shippable(conn, reel_id)
            key = locks_svc.reel_lock_key(reel_id)
            locks_svc.acquire(conn, key, actor, "正式裁切发运")
            try:
                left = float(reel["residual_m"]) - float(cut_m)  # type: ignore[index]
                conn.execute("UPDATE reels SET residual_m=? WHERE id=?", (left, reel_id))
                if left <= 0.01:
                    conn.execute("UPDATE reels SET status=? WHERE id=?", ("已发运清空", reel_id))
                    bay = reel.get("rack_bay") if reel else ""  # type: ignore[union-attr]
                    if bay:
                        bay_svc.release_one(conn, bay)
                        conn.execute("UPDATE reels SET rack_bay='' WHERE id=?", (reel_id,))
                else:
                    conn.execute("UPDATE reels SET status=? WHERE id=?", ("部分发运", reel_id))
                conn.execute(
                    "INSERT INTO cut_orders(order_code,reel_id,cut_m,dest,status,is_shadow,created_at,operator,note) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        order_code.strip(),
                        reel_id,
                        float(cut_m),
                        dest.strip(),
                        "正式",
                        0,
                        _now(),
                        actor,
                        note or "",
                    ),
                )
                oid = conn.execute("SELECT last_insert_rowid() AS i").fetchone()["i"]
                audit_svc.write(
                    conn,
                    actor,
                    "cut_formal",
                    order_code,
                    f"reel={reel_id} cut={cut_m} left={left}",
                )
            finally:
                locks_svc.release(conn, key, actor)
            if own_tx:
                conn.commit()
        except Exception:
            if own_tx:
                conn.rollback()
            raise
    return get_order(conn, oid)  # type: ignore[return-value]


def create_shadow(
    conn: sqlite3.Connection,
    order_code: str,
    reel_id: int,
    cut_m: float,
    dest: str,
    actor: str,
    note: str = "",
) -> dict:
    """路径乙：只写影子裁切单，不扣余长；升正时再扣。"""
    reel = reel_svc.get_reel(conn, reel_id)
    assert_cut_within_residual(reel, cut_m)
    try:
        conn.execute(
            "INSERT INTO cut_orders(order_code,reel_id,cut_m,dest,status,is_shadow,created_at,operator,note) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (
                order_code.strip(),
                reel_id,
                float(cut_m),
                dest.strip(),
                "影子",
                1,
                _now(),
                actor,
                note or "",
            ),
        )
    except sqlite3.IntegrityError as e:
        raise RuleError("发运单号已存在") from e
    oid = conn.execute("SELECT last_insert_rowid() AS i").fetchone()["i"]
    audit_svc.write(conn, actor, "cut_shadow", order_code, f"reel={reel_id} cut={cut_m}")
    return get_order(conn, oid)  # type: ignore[return-value]


def promote_shadow(conn: sqlite3.Connection, order_id: int, actor: str) -> dict:
    """影子升正走同一发运落库路径：等级联查与升正扣减同一事务。"""
    with _SHIP_TX_LOCK:
        own_tx = _begin_ship_tx(conn)
        try:
            order = get_order(conn, order_id)
            if not order or not int(order["is_shadow"]):
                raise RuleError("不是影子发运单")
            reel_id = int(order["reel_id"])
            reel = reel_svc.get_reel(conn, reel_id)
            assert_cut_within_residual(reel, float(order["cut_m"]))
            _assert_reel_shippable(conn, reel_id)
            key = locks_svc.reel_lock_key(reel_id)
            locks_svc.acquire(conn, key, actor, "影子裁切升正")
            try:
                left = float(reel["residual_m"]) - float(order["cut_m"])  # type: ignore[index]
                conn.execute("UPDATE reels SET residual_m=? WHERE id=?", (left, reel_id))
                if left <= 0.01:
                    conn.execute("UPDATE reels SET status=? WHERE id=?", ("已发运清空", reel_id))
                    bay = reel.get("rack_bay") if reel else ""  # type: ignore[union-attr]
                    if bay:
                        bay_svc.release_one(conn, bay)
                        conn.execute("UPDATE reels SET rack_bay='' WHERE id=?", (reel_id,))
                else:
                    conn.execute("UPDATE reels SET status=? WHERE id=?", ("部分发运", reel_id))
                conn.execute(
                    "UPDATE cut_orders SET is_shadow=0, status=? WHERE id=?",
                    ("正式", order_id),
                )
                audit_svc.write(conn, actor, "cut_promote", order["order_code"], f"left={left}")
            finally:
                locks_svc.release(conn, key, actor)
            if own_tx:
                conn.commit()
        except Exception:
            if own_tx:
                conn.rollback()
            raise
    return get_order(conn, order_id)  # type: ignore[return-value]


def desk(conn: sqlite3.Connection) -> dict[str, Any]:
    orders = list_orders(conn)
    blocked: dict[int, dict] = {}
    for row in conn.execute(
        "SELECT reel_id, grade FROM proof_tests WHERE is_shadow=0 AND grade='不合格' ORDER BY id"
    ).fetchall():
        blocked[int(row["reel_id"])] = {
            "reel_id": int(row["reel_id"]),
            "grade": row["grade"],
            "ship_verdict": "禁发运",
        }
    return {
        "formal": [o for o in orders if not int(o["is_shadow"])],
        "shadow": [o for o in orders if int(o["is_shadow"])],
        "total_cut_m": round(
            sum(float(o["cut_m"]) for o in orders if not int(o["is_shadow"])), 2
        ),
        "blocked_reels": list(blocked.values()),
    }
