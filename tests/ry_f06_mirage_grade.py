"""ropeyard-06 失败测乙：裁切发运页把不合格映成可发运假绿则测不绿。

裁切发运页对不合格卷盘必须明示「禁发运」并锁死选择，不得把不合格卷盘
渲染成普通可发运选项（假绿）。盯点：/api/cut/desk 须给出禁发运账，
页面模板须消费该账并禁用选项 —— 只改页角标不算数。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "ry_f06_fail_ship.json"
PAGE = ROOT / "frontend" / "js" / "views" / "cut_ship.js"
FAIL_REEL = 2  # REEL-2401-B：首检一级 + 复检不合格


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


def test_cut_desk_exposes_failed_reel_as_blocked(client, head):
    """发运台账必须标出不合格卷盘为禁发运，页面才有真账可依。"""
    r = client.get("/api/cut/desk", headers=head)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    blocked = data.get("blocked_reels")
    assert blocked is not None, "裁切发运台账缺少 blocked_reels 禁发运账"
    hit = [b for b in blocked if int(b.get("reel_id", -1)) == FAIL_REEL]
    assert hit, f"不合格卷盘 {FAIL_REEL} 未入禁发运账: {blocked}"
    assert hit[0].get("grade") == "不合格"
    assert "禁发运" in str(hit[0].get("ship_verdict", "")), "禁发运账未明示禁发运"


def test_cut_ship_page_gates_failed_reel():
    """裁切发运页模板须消费禁发运账：禁用不合格选项并明示禁发运章。"""
    src = PAGE.read_text(encoding="utf-8")
    assert "blocked_reels" in src, "页面未消费裁切台禁发运账 blocked_reels"
    assert ":disabled" in src, "页面未禁用不合格卷盘的发运选项（假绿）"
    assert "禁发运" in src, "页面未渲染禁发运标识（假绿）"
