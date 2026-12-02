"""ropeyard-06 失败测甲：不合格卷盘仍插入 formal 发运单则测不绿。

夹具 fixtures/ry_f06_fail_ship.json：REEL-2401-B 首检一级 → 复检不合格，
两笔正式检错位并存（不合格章已落）。发运落库路径必须联查全部正式检等级，
不合格时正式发运区保持零新增行、卷盘余长不动。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "ry_f06_fail_ship.json"
FAIL_REEL = 2  # REEL-2401-B：首检一级 + 复检不合格
PASS_REEL = 1  # REEL-2401-A：正式检特级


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


def _formal_cut_count(client, head) -> int:
    r = client.get("/api/cut/desk", headers=head)
    assert r.status_code == 200
    return len(r.json()["data"]["formal"])


def _reel_residual(client, head, reel_id: int) -> float:
    r = client.get("/api/reels", headers=head)
    assert r.status_code == 200
    for item in r.json()["items"]:
        if item["id"] == reel_id:
            return float(item["residual_m"])
    raise AssertionError(f"卷盘 {reel_id} 不存在")


def test_failed_reel_formal_cut_rejected(client, head):
    """不合格章已落的卷盘，正式发运写口必须整笔拒绝、零新增行、余长不动。"""
    before = _formal_cut_count(client, head)
    residual_before = _reel_residual(client, head, FAIL_REEL)
    r = client.post(
        "/api/cut/orders",
        headers=head,
        json={
            "order_code": "CUT-RY06-F01",
            "reel_id": FAIL_REEL,
            "cut_m": 100.0,
            "dest": "港作系泊仓",
            "mode": "formal",
        },
    )
    assert r.status_code == 400, f"不合格卷盘却放行正式发运: {r.status_code} {r.text}"
    assert "不合格" in r.json()["error"]
    assert _formal_cut_count(client, head) == before, "正式发运区出现新增行"
    assert _reel_residual(client, head, FAIL_REEL) == residual_before, "余长被扣"


def test_failed_reel_shadow_promote_rejected(client, head):
    """影子发运升正同样受等级闸约束，不得绕过正式写口。"""
    before = _formal_cut_count(client, head)
    r = client.post(
        "/api/cut/orders",
        headers=head,
        json={
            "order_code": "CUT-RY06-F02",
            "reel_id": FAIL_REEL,
            "cut_m": 50.0,
            "dest": "港作系泊仓",
            "mode": "shadow",
        },
    )
    assert r.status_code == 200, r.text
    oid = r.json()["item"]["id"]
    r2 = client.post(f"/api/cut/orders/{oid}/promote", headers=head)
    assert r2.status_code == 400, f"不合格卷盘影子升正却放行: {r2.status_code} {r2.text}"
    assert "不合格" in r2.json()["error"]
    assert _formal_cut_count(client, head) == before, "升正后正式发运区出现新增行"


def test_passed_reel_formal_cut_still_ok(client, head):
    """等级闸不得误伤：合格卷盘正式发运照常落库。"""
    r = client.post(
        "/api/cut/orders",
        headers=head,
        json={
            "order_code": "CUT-RY06-F03",
            "reel_id": PASS_REEL,
            "cut_m": 50.0,
            "dest": "港作系泊仓",
            "mode": "formal",
        },
    )
    assert r.status_code == 200, f"合格卷盘被误拦: {r.status_code} {r.text}"
    assert r.json()["item"]["is_shadow"] == 0
