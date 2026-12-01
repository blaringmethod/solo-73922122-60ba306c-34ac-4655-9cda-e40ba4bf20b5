"""Concurrency tests for the review-card desk.

Invariants under real threads against a real SQLite file:

* A ticket is always evaluated against the sync points committed at the moment
  it is written -- never a snapshot read before a concurrent correction.
* One card is never reserved by two tickets at once.
* A return and a concurrent borrow both land; the card becomes idle and the
  later ticket may take it.
"""

import os
import tempfile
import threading

import pytest
from fastapi.testclient import TestClient

from app.main import create_app

GROUP_A = [(1000, 1010, 5000), (2000, 2010, 6000)]  # delta [3990, 4000]
GROUP_B = [(1035, 1040, 5000), (2035, 2040, 6000)]  # delta [3960, 3965]


@pytest.fixture()
def client():
    app = create_app(os.path.join(tempfile.mkdtemp(), "relay.db"))
    with TestClient(app) as c:
        yield c


def put_sync(client, group):
    return client.put(
        "/api/sync-points",
        json={
            "sync_points": [
                {"a_from_ms": a0, "a_to_ms": a1, "b_ms": b} for a0, a1, b in group
            ]
        },
    )


def make_handover(client, b_ms=5470):
    r = client.post(
        "/api/handovers",
        json={
            "label": "并发",
            "zone_a_from_ms": 0,
            "zone_a_to_ms": 10000,
            "handover_b_ms": b_ms,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["handover"]["id"]


def borrow(client, handover_ids):
    return client.post("/api/tickets", json={"handover_ids": handover_ids})


def register(client, cards):
    return client.post(
        "/api/review-cards",
        json={
            "cards": [
                {
                    "card_no": card_no,
                    "segments": [{"from_ms": f, "to_ms": t} for f, t in segments],
                }
                for card_no, segments in cards
            ]
        },
    )


def run_threads(targets):
    barrier = threading.Barrier(len(targets))

    def wrap(fn):
        barrier.wait()
        return fn()

    threads = [threading.Thread(target=wrap, args=(fn,)) for fn in targets]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def test_concurrent_borrows_never_share_a_card(client):
    put_sync(client, GROUP_A)
    hid = make_handover(client)
    # Four idle cards that each cover the requirement.
    register(client, [(f"C{i}", [(0, 10000)]) for i in range(4)])

    results = []
    lock = threading.Lock()

    def attempt():
        r = borrow(client, [hid])
        with lock:
            results.append(r)

    run_threads([attempt] * 12)

    assert all(r.status_code in (200, 201) for r in results)
    granted = [
        r.json()
        for r in results
        if r.status_code == 201 and r.json().get("status") == "reserved"
    ]
    assert len(granted) == 4
    used = []
    for ticket in granted:
        for card in ticket["cards"]:
            used.append(card["card_id"])
    assert len(used) == len(set(used)) == 4


def test_return_versus_borrow_both_land(client):
    """A return and a concurrent borrow are serialised, never interleaved.

    Depending on which writer wins, the concurrent borrow either gets the card
    (return committed first) or reports the gap (borrow committed first).  In
    either case the return must land, and the card is never held by two
    tickets.  Once every ticket is returned the card is lendable again.
    """

    put_sync(client, GROUP_A)
    hid = make_handover(client)
    register(client, [("C1", [(0, 10000)])])

    first = borrow(client, [hid]).json()
    assert first["status"] == "reserved"

    return_result = []
    borrow_result = []
    barrier = threading.Barrier(2)

    def do_return():
        barrier.wait()
        return_result.append(client.post(f"/api/tickets/{first['id']}/return"))

    def do_borrow():
        barrier.wait()
        borrow_result.append(borrow(client, [hid]))

    run_threads([do_return, do_borrow])

    assert return_result[0].status_code == 200
    assert return_result[0].json()["status"] == "returned"
    concurrent = borrow_result[0]
    assert concurrent.status_code in (200, 201)
    assert concurrent.json()["status"] in ("reserved", "insufficient_coverage")

    tickets = client.get("/api/tickets").json()["tickets"]
    reserved = [t for t in tickets if t["status"] == "reserved"]
    held = [c["card_id"] for t in reserved for c in t["cards"]]
    assert len(held) == len(set(held)) <= 1
    cards = client.get("/api/review-cards").json()["cards"]
    assert {c["loaned_to_ticket_id"] for c in cards} == (
        {reserved[0]["id"]} if reserved else {None}
    )

    for ticket in reserved:
        assert client.post(f"/api/tickets/{ticket['id']}/return").status_code == 200
    after = borrow(client, [hid])
    assert after.status_code == 201
    assert [c["card_no"] for c in after.json()["cards"]] == ["C1"]


def test_correction_during_borrow_uses_committed_offset(client):
    """Every issued ticket's periods match the offset it was written against.

    We cannot observe the transaction internals from here, but we can assert
    the strong end-to-end invariant: each ticket's stored offset is one of the
    two legal groups, and its required periods are exactly the inclusive range
    implied by that stored offset.
    """

    put_sync(client, GROUP_A)
    hid = make_handover(client)  # b = 5470

    def correct():
        put_sync(client, GROUP_B)

    def issue():
        borrow(client, [hid])

    run_threads([correct] * 6 + [issue] * 6)

    for ticket in client.get("/api/tickets").json()["tickets"]:
        lo = ticket["offset_from_ms"]
        hi = ticket["offset_to_ms"]
        assert (lo, hi) in {(3990, 4000), (3960, 3965)}
        assert ticket["required_periods"] == [
            {"handover_id": hid, "from_ms": 5470 - hi, "to_ms": 5470 - lo}
        ]


def test_return_can_land_while_selection_is_computing(client, monkeypatch):
    """Selection runs on a snapshot; a return may commit while it computes.

    The ticket must still be issued against the state at landing time, so the
    card returned mid-search is picked (lower id) even though the snapshot the
    search began from did not include it.
    """

    import app.service as service

    put_sync(client, GROUP_A)
    hid = make_handover(client)
    # Two cards.  C1 (lower id) is tied up by an earlier ticket; C2 is idle.
    register(client, [("C1", [(0, 10000)]), ("C2", [(0, 10000)])])
    first = borrow(client, [hid]).json()
    assert [c["card_no"] for c in first["cards"]] == ["C1"]

    real_plan = service.plan_cards
    entered = threading.Event()
    proceed = threading.Event()
    calls = {"n": 0}

    def gated_plan(requirements, cards):
        calls["n"] += 1
        if calls["n"] == 1:
            entered.set()
            assert proceed.wait(timeout=10)
        return real_plan(requirements, cards)

    monkeypatch.setattr(service, "plan_cards", gated_plan)

    result = []
    borrower = threading.Thread(target=lambda: result.append(borrow(client, [hid])))
    borrower.start()
    assert entered.wait(timeout=10)

    # The search is holding no write lock: this return commits immediately.
    returned = client.post(f"/api/tickets/{first['id']}/return")
    assert returned.status_code == 200
    assert returned.json()["status"] == "returned"

    proceed.set()
    borrower.join(timeout=30)
    assert not borrower.is_alive()

    ticket = result[0]
    assert ticket.status_code == 201, ticket.text
    # Landing-time state: both cards were idle; the lower id wins.
    assert [c["card_no"] for c in ticket.json()["cards"]] == ["C1"]
