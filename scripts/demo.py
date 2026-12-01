"""Drive the live API through the demonstration: judge, publish, withdraw.

Usage: python scripts/demo.py http://127.0.0.1:8011
"""

import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"


def call(method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def show(title, pair):
    status, body = pair
    print(f"\n=== {title}  -> HTTP {status}")
    print(json.dumps(body, ensure_ascii=False, indent=2))


show("1. 记录对时点（两组闪光，求固定时差）", call("PUT", "/api/sync-points", {
    "sync_points": [
        {"a_from_ms": 1000, "a_to_ms": 1010, "b_ms": 5000},
        {"a_from_ms": 2000, "a_to_ms": 2010, "b_ms": 6000},
    ],
}))

show("2. 记录交棒（A 机区内 [1470,1480]，B 机 5470）", call("POST", "/api/handovers", {
    "label": "第 1 棒 → 第 2 棒",
    "zone_a_from_ms": 1470,
    "zone_a_to_ms": 1480,
    "handover_b_ms": 5470,
}))

show("3. 公布判定", call("POST", "/api/handovers/1/publication"))
show("4. 观众查询", call("GET", "/api/public/announcements"))

show("5. 整组更正对时点（时差改变，判定不再成立）", call("PUT", "/api/sync-points", {
    "sync_points": [
        {"a_from_ms": 1035, "a_to_ms": 1040, "b_ms": 5000},
        {"a_from_ms": 2035, "a_to_ms": 2040, "b_ms": 6000},
    ],
}))
show("6. 观众查询（公告已随之撤下）", call("GET", "/api/public/announcements"))
show("7. 撤回记录", call("GET", "/api/publications/retractions"))

show("8. 更正后重新公布（需重新签名）", call("POST", "/api/handovers/1/publication"))
show("9. 裁判手动撤回", call("POST", "/api/handovers/1/publication/retraction",
                              {"reason": "裁判复核"}))
show("10. 观众查询（已无公告）", call("GET", "/api/public/announcements"))

show("11. 退回无共同解的对时点", call("PUT", "/api/sync-points", {
    "sync_points": [
        {"a_from_ms": 1000, "a_to_ms": 1010, "b_ms": 5000},
        {"a_from_ms": 2000, "a_to_ms": 2010, "b_ms": 6100},
    ],
}))
show("12. 当前对时点（旧记录未被破坏）", call("GET", "/api/sync-points"))
