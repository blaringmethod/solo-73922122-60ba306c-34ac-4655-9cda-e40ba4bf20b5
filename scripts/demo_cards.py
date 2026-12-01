"""Drive the review-card desk: register, borrow, compete, return, gaps.

Usage: python scripts/demo_cards.py http://127.0.0.1:8000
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


show("1. 对时点：时差 [3990, 4000]", call("PUT", "/api/sync-points", {
    "sync_points": [
        {"a_from_ms": 1000, "a_to_ms": 1010, "b_ms": 5000},
        {"a_from_ms": 2000, "a_to_ms": 2010, "b_ms": 6000},
    ],
}))

show("2. 两次交棒（B 机 5470 / 6470）", call("POST", "/api/handovers", {
    "label": "第 1 棒", "zone_a_from_ms": 1470, "zone_a_to_ms": 1480,
    "handover_b_ms": 5470,
}))
show("  第 2 棒", call("POST", "/api/handovers", {
    "label": "第 2 棒", "zone_a_from_ms": 2470, "zone_a_to_ms": 2480,
    "handover_b_ms": 6470,
}))
show("  第 3 棒（可能时刻 [1420,1430]）", call("POST", "/api/handovers", {
    "label": "第 3 棒", "zone_a_from_ms": 1420, "zone_a_to_ms": 1430,
    "handover_b_ms": 5420,
}))

show("3. 登记 4 张卡及其录像时段", call("POST", "/api/review-cards", {
    "cards": [
        {"card_no": "A-01", "segments": [{"from_ms": 1000, "to_ms": 1600}]},
        {"card_no": "A-02", "segments": [{"from_ms": 1500, "to_ms": 2600}]},
        {"card_no": "A-03", "segments": [{"from_ms": 2600, "to_ms": 3000}]},
        {"card_no": "A-04",
         "segments": [{"from_ms": 0, "to_ms": 1400},
                      {"from_ms": 1500, "to_ms": 1700}]},
    ],
}))

show("4. 借两棒：选出最少的 2 张（A-04 够不到第 2 棒，故 A-01 + A-02）", call(
    "POST", "/api/tickets", {"handover_ids": [1, 2]}))

show("5. 第二单借第 1、3 棒（A-01 已被占，A-04 的 1401–1499 空档切掉第 1 棒 → 缺口，不占卡）",
     call("POST", "/api/tickets", {"handover_ids": [1, 3]}))

show("6. 按单号归还第 1 单", call("POST", "/api/tickets/1/return"))

show("7. 归还后再借第 3 棒 [1420,1430]：A-01 与 A-04 都覆盖，按卡 id 取 A-01", call(
    "POST", "/api/tickets", {"handover_ids": [3]}))

show("8. 当前卡状态", call("GET", "/api/review-cards"))

show("9. A-04 覆盖不了第 1 棒：其空档 [1401,1499] 与 [1470,1480] 相交 → 缺口，不占卡",
     call("POST", "/api/tickets", {"handover_ids": [1]}))
