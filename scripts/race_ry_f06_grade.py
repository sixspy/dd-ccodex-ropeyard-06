"""ropeyard-06 并发双请求压迫脚本：等级写 × 发运写争用。

每轮先落错位双章卷盘（首检一级 + 复检不合格），再并发双请求：
  甲·发运写 POST /api/cut/orders(mode=formal)
  乙·等级写 POST /api/proof/tests(不合格复检，正式)
盯点：等级发运互斥 —— 双成即脏行（不合格章与正式发运单同卷并存）。

压迫目标：120 轮（>110）。真起 uvicorn 服务，双线程并发打 HTTP。

用法：
  python3 scripts/race_ry_f06_grade.py [--rounds 120] [--port 12931]
退出码：0=全程互斥无脏行；1=出现双成/脏行（事故未堵）。
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FIXTURE = ROOT / "fixtures" / "ry_f06_fail_ship.json"


def _http(port: int, method: str, path: str, token: str | None = None, body: dict | None = None) -> tuple[int, dict]:
    import json as _json

    data = _json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, _json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, _json.loads(e.read().decode() or "{}")


def _plant(db_path: str, seq: int) -> int:
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.execute(
            "INSERT INTO reels(reel_code,run_id,length_m,residual_m,diameter_mm,status,rack_bay,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (f"REEL-RY06-RACE-{seq}", 1, 500.0, 500.0, 16.0, "已检不合格", "", "2026-12-02T00:00:00Z"),
        )
        rid = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO proof_tests(test_code,reel_id,run_id,break_kn,elongation_pct,grade,status,is_shadow,created_at,operator) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (f"PRF-RY06-RACE-{seq}A", rid, 1, 40.0, 12.0, "一级", "正式", 0, "2026-12-02T00:01:00Z", "foreman"),
        )
        conn.execute(
            "INSERT INTO proof_tests(test_code,reel_id,run_id,break_kn,elongation_pct,grade,status,is_shadow,created_at,operator) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (f"PRF-RY06-RACE-{seq}B", rid, 1, 20.0, 25.0, "不合格", "正式", 0, "2026-12-02T00:02:00Z", "foreman"),
        )
        conn.commit()
        return rid
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=120, help="压迫轮次（须>110）")
    ap.add_argument("--port", type=int, default=12931)
    args = ap.parse_args()
    if args.rounds <= 110:
        print("!! 压迫目标必须大于110轮", file=sys.stderr)
        return 2

    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    os.environ["ROPEYARD_DB"] = tmp.name

    from backend.db import connect, init_schema, seed_if_empty

    conn = connect(Path(tmp.name))
    init_schema(conn)
    seed_if_empty(conn, FIXTURE)
    conn.close()

    import uvicorn

    from app import app

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(100):
        try:
            code, _ = _http(args.port, "GET", "/api/health")
            if code == 200:
                break
        except OSError:
            time.sleep(0.1)
    else:
        print("!! 服务未就绪", file=sys.stderr)
        return 2

    _, login = _http(args.port, "POST", "/api/login", body={"username": "foreman", "password": "rope-demo"})
    token = login["token"]

    both_ok = 0
    cut_ok = 0
    proof_ok = 0
    errors: list[str] = []
    for i in range(args.rounds):
        rid = _plant(tmp.name, i)
        pair: dict[str, int] = {}

        def fire_cut() -> None:
            code, _ = _http(
                args.port,
                "POST",
                "/api/cut/orders",
                token,
                {"order_code": f"CUT-RY06-RACE-{i}", "reel_id": rid, "cut_m": 100.0, "dest": "港作系泊仓", "mode": "formal"},
            )
            pair["cut"] = code

        def fire_proof() -> None:
            code, _ = _http(
                args.port,
                "POST",
                "/api/proof/tests",
                token,
                {"test_code": f"PRF-RY06-RACE-{i}C", "reel_id": rid, "break_kn": 18.0, "elongation_pct": 30.0, "mode": "formal"},
            )
            pair["proof"] = code

        t1 = threading.Thread(target=fire_cut)
        t2 = threading.Thread(target=fire_proof)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        cut_ok += 1 if pair.get("cut") == 200 else 0
        proof_ok += 1 if pair.get("proof") == 200 else 0
        if pair.get("cut") == 200 and pair.get("proof") == 200:
            both_ok += 1
            errors.append(f"轮{i}: 双成 reel={rid}")

    conn = sqlite3.connect(tmp.name)
    dirty = conn.execute(
        "SELECT DISTINCT c.order_code FROM cut_orders c "
        "JOIN proof_tests p ON p.reel_id = c.reel_id "
        "WHERE c.is_shadow=0 AND p.is_shadow=0 AND p.grade='不合格'"
    ).fetchall()
    conn.close()

    print(f"轮次={args.rounds} 发运写200={cut_ok} 等级写200={proof_ok} 双成={both_ok} 脏行={len(dirty)}")
    if both_ok or dirty:
        print("!! 等级发运未互斥：双成/脏行存在（不合格章与正式发运单同卷并存）")
        for line in errors[:5]:
            print("  ", line)
        for row in dirty[:5]:
            print("   脏行:", row[0])
        server.should_exit = True
        return 1
    print("OK 等级发运互斥：全程无双成、无脏行")
    server.should_exit = True
    return 0


if __name__ == "__main__":
    sys.exit(main())
