"""ropeyard-06 争用失败测：等级写与发运写互斥，双成脏行则测不绿。

每轮先落错位双章夹具（首检一级 + 复检不合格），再并发双请求：
  甲·发运写 POST /api/cut/orders(mode=formal)
  乙·等级写 POST /api/proof/tests(不合格复检)
等级闸与发运闸必须互斥收口：不许双成，更不许正式发运单与不合格章同卷并存。
压迫轮次 120（>110）。
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "ry_f06_fail_ship.json"
ROUNDS = int(os.environ.get("RY_F06_RACE_ROUNDS", "120"))  # 压迫目标 >110


def _fresh_db() -> str:
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    return tmp.name


@pytest.fixture(scope="module")
def client():
    os.environ["ROPEYARD_DB"] = _fresh_db()
    import app as app_module
    from backend.db import connect, init_schema, seed_if_empty

    app_module._conn = None
    conn = connect(Path(os.environ["ROPEYARD_DB"]))
    init_schema(conn)
    seed_if_empty(conn, FIXTURE)
    conn.close()
    with TestClient(app_module.app) as c:
        yield c
    app_module._conn = None
    os.environ["ROPEYARD_DB"] = _fresh_db()


@pytest.fixture(scope="module")
def head(client):
    r = client.post("/api/login", json={"username": "foreman", "password": "rope-demo"})
    assert r.status_code == 200, r.text
    return {"X-Token": r.json()["token"]}


def _plant_misaligned_reel(db_path: str, seq: int) -> int:
    """落错位双章：首检一级（id小）+ 复检不合格（id大），返回卷盘 id。"""
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.execute(
            "INSERT INTO reels(reel_code,run_id,length_m,residual_m,diameter_mm,status,rack_bay,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (f"REEL-RY06-R{seq}", 1, 500.0, 500.0, 16.0, "已检不合格", "", "2026-12-02T00:00:00Z"),
        )
        rid = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO proof_tests(test_code,reel_id,run_id,break_kn,elongation_pct,grade,status,is_shadow,created_at,operator) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (f"PRF-RY06-R{seq}A", rid, 1, 40.0, 12.0, "一级", "正式", 0, "2026-12-02T00:01:00Z", "foreman"),
        )
        conn.execute(
            "INSERT INTO proof_tests(test_code,reel_id,run_id,break_kn,elongation_pct,grade,status,is_shadow,created_at,operator) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (f"PRF-RY06-R{seq}B", rid, 1, 20.0, 25.0, "不合格", "正式", 0, "2026-12-02T00:02:00Z", "foreman"),
        )
        conn.commit()
        return rid
    finally:
        conn.close()


def test_grade_and_ship_mutually_exclusive(client, head):
    db_path = os.environ["ROPEYARD_DB"]
    outcomes: list[tuple[int, int, int]] = []  # (reel_id, cut_status, proof_status)

    for i in range(ROUNDS):
        rid = _plant_misaligned_reel(db_path, i)
        pair: dict[str, int] = {}

        def fire_cut() -> None:
            r = client.post(
                "/api/cut/orders",
                headers=head,
                json={
                    "order_code": f"CUT-RY06-R{i}",
                    "reel_id": rid,
                    "cut_m": 100.0,
                    "dest": "港作系泊仓",
                    "mode": "formal",
                },
            )
            pair["cut"] = r.status_code

        def fire_proof() -> None:
            r = client.post(
                "/api/proof/tests",
                headers=head,
                json={
                    "test_code": f"PRF-RY06-R{i}C",
                    "reel_id": rid,
                    "break_kn": 18.0,
                    "elongation_pct": 30.0,
                    "mode": "formal",
                },
            )
            pair["proof"] = r.status_code

        t_cut = threading.Thread(target=fire_cut)
        t_proof = threading.Thread(target=fire_proof)
        t_cut.start()
        t_proof.start()
        t_cut.join()
        t_proof.join()
        outcomes.append((rid, pair["cut"], pair["proof"]))

    # 互斥：等级写与发运写不许双成
    both_ok = [o for o in outcomes if o[1] == 200 and o[2] == 200]
    assert not both_ok, f"等级发运双成: {both_ok[:5]}"

    # 账实：凡落不合格章的卷盘，正式发运区不得有其发运单（脏行）
    conn = sqlite3.connect(db_path)
    try:
        dirty = conn.execute(
            "SELECT DISTINCT c.order_code FROM cut_orders c "
            "JOIN proof_tests p ON p.reel_id = c.reel_id "
            "WHERE c.is_shadow=0 AND p.is_shadow=0 AND p.grade='不合格'"
        ).fetchall()
    finally:
        conn.close()
    assert not dirty, f"不合格章与正式发运单同卷并存（脏行）: {dirty[:5]} 共{len(dirty)}笔"
