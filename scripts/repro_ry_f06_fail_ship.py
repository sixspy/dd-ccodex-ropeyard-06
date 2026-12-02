"""ropeyard-06 事故复现：不合格卷盘却正式发运。

夹具 fixtures/ry_f06_fail_ship.json：
  REEL-2401-B（机次 RUN-2401 已结批）首检一级 → 复检不合格，两笔正式检错位并存；
  不合格章已落，裁切发运闸只联查首行旧章。

复现动作：对该卷盘走正式发运写口 POST /api/cut/orders(mode=formal)。
期望（修复后）：400 拒绝，正式发运区零新增行，卷盘余长不动。
事故（修复前）：200 放行，cut_orders 落正式发运行，余长被扣 —— 不合格章与发运单错位。

用法：python3 scripts/repro_ry_f06_fail_ship.py
退出码：0=闸口有效（已修复）；1=事故复现（不合格仍正式发运）。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["ROPEYARD_DB"] = _tmp.name

from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402
from backend.db import connect, init_schema, seed_if_empty  # noqa: E402

FIXTURE = ROOT / "fixtures" / "ry_f06_fail_ship.json"
REEL_ID = 2  # REEL-2401-B：首检一级 + 复检不合格


def main() -> int:
    # 用夹具冷启动种子
    conn = connect(Path(_tmp.name))
    init_schema(conn)
    seed_if_empty(conn, FIXTURE)
    conn.close()

    client = TestClient(app)
    tok = client.post("/api/login", json={"username": "foreman", "password": "rope-demo"}).json()["token"]
    H = {"X-Token": tok}

    print("== 账前 ==")
    db = connect(Path(_tmp.name))
    for row in db.execute(
        "SELECT id,test_code,grade,is_shadow FROM proof_tests WHERE reel_id=? ORDER BY id", (REEL_ID,)
    ):
        print("  检定:", tuple(row))
    before = db.execute("SELECT COUNT(*) AS c FROM cut_orders WHERE is_shadow=0").fetchone()["c"]
    residual_before = db.execute("SELECT residual_m FROM reels WHERE id=?", (REEL_ID,)).fetchone()["residual_m"]
    print(f"  正式发运行数={before}  卷盘余长={residual_before}")

    print("== 裁切台对不合格卷盘落正式发运 ==")
    r = client.post(
        "/api/cut/orders",
        headers=H,
        json={"order_code": "CUT-RY06-REPRO", "reel_id": REEL_ID, "cut_m": 100.0, "dest": "港作系泊仓", "mode": "formal"},
    )
    print(f"  HTTP {r.status_code}  {r.json()}")

    print("== 账后 ==")
    after = db.execute("SELECT COUNT(*) AS c FROM cut_orders WHERE is_shadow=0").fetchone()["c"]
    residual_after = db.execute("SELECT residual_m FROM reels WHERE id=?", (REEL_ID,)).fetchone()["residual_m"]
    for row in db.execute("SELECT id,order_code,reel_id,cut_m,status,is_shadow FROM cut_orders"):
        print("  发运:", tuple(row))
    print(f"  正式发运行数={after}  卷盘余长={residual_after}")
    db.close()

    dirty = r.status_code == 200 and after > before
    if dirty:
        print("!! 事故复现：不合格卷盘却正式发运（正式发运区新增行，余长被扣）")
        return 1
    print("OK 闸口有效：不合格禁发运，正式发运区零新增行")
    return 0


if __name__ == "__main__":
    sys.exit(main())
