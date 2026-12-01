"""End-to-end tests for the review-card borrowing desk."""

import os
import tempfile

import pytest
from fastapi.testclient import TestClient

from app.main import create_app

# Reference sync group: delta in [3990, 4000].
GROUP = [(1000, 1010, 5000), (2000, 2010, 6000)]


@pytest.fixture()
def client():
    app = create_app(os.path.join(tempfile.mkdtemp(), "relay.db"))
    with TestClient(app) as c:
        yield c


def put_sync(client, group=GROUP):
    return client.put(
        "/api/sync-points",
        json={
            "sync_points": [
                {"a_from_ms": a0, "a_to_ms": a1, "b_ms": b} for a0, a1, b in group
            ]
        },
    )


def make_handover(client, zone_from, zone_to, b_ms, label=""):
    r = client.post(
        "/api/handovers",
        json={
            "label": label,
            "zone_a_from_ms": zone_from,
            "zone_a_to_ms": zone_to,
            "handover_b_ms": b_ms,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def register(client, cards):
    """cards: list of (card_no, [(from, to), ...])."""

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


def borrow(client, handover_ids):
    return client.post("/api/tickets", json={"handover_ids": handover_ids})


def ticket_card_nos(client, ticket):
    return [c["card_no"] for c in ticket["cards"]]


# ------------------------------------------------------------------ registry


def test_register_and_list_cards(client):
    r = register(client, [("A-01", [(0, 100), (200, 300)]), ("A-02", [])])
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["total"] == 2
    assert body["cards"][0]["card_no"] == "A-01"
    assert body["cards"][0]["segments"] == [
        {"from_ms": 0, "to_ms": 100},
        {"from_ms": 200, "to_ms": 300},
    ]
    listed = client.get("/api/review-cards").json()["cards"]
    assert [c["card_no"] for c in listed] == ["A-01", "A-02"]


def test_cannot_register_more_than_twelve_in_total(client):
    r = register(client, [(f"C{i:02d}", [(0, 10)]) for i in range(12)])
    assert r.status_code == 201, r.text
    r = register(client, [("C99", [(0, 10)])])
    assert r.status_code == 409
    assert "12" in r.json()["detail"]


def test_duplicate_card_no_rejected(client):
    register(client, [("A-01", [])])
    assert register(client, [("A-01", [])]).status_code == 409
    assert register(client, [("B-1", []), ("B-1", [])]).status_code == 409


def test_inverted_segment_rejected(client):
    r = client.post(
        "/api/review-cards",
        json={"cards": [{"card_no": "X", "segments": [{"from_ms": 10, "to_ms": 5}]}]},
    )
    assert r.status_code == 422


# -------------------------------------------------------------------- borrow


def test_borrow_picks_minimum_cards_and_occupies_them(client):
    put_sync(client)
    make_handover(client, 1470, 1480, 5470)  # possible [1470, 1480]
    make_handover(client, 2470, 2480, 6470)  # possible [2470, 2480]
    register(
        client,
        [
            ("C1", [(1000, 1600)]),
            ("C2", [(1500, 2600)]),
            ("C3", [(2600, 3000)]),
        ],
    )
    r = borrow(client, [1, 2])
    assert r.status_code == 201, r.text
    ticket = r.json()
    assert ticket["status"] == "reserved"
    assert [c["card_no"] for c in ticket["cards"]] == ["C1", "C2"]
    assert ticket["required_periods"] == [
        {"handover_id": 1, "from_ms": 1470, "to_ms": 1480},
        {"handover_id": 2, "from_ms": 2470, "to_ms": 2480},
    ]
    cards = {c["card_no"]: c for c in client.get("/api/review-cards").json()["cards"]}
    assert cards["C1"]["loaned_to_ticket_id"] == ticket["id"]
    assert cards["C2"]["loaned_to_ticket_id"] == ticket["id"]
    assert cards["C3"]["loaned_to_ticket_id"] is None


def test_required_period_uses_inclusive_ends_from_sync_points(client):
    # delta = [3990, 4000]; b = 5470 -> possible = [5470-4000, 5470-3990]
    put_sync(client, [(1000, 1010, 5000), (2000, 2010, 6000)])
    make_handover(client, 0, 10000, 5470)
    register(client, [("C1", [(1470, 1480)])])
    ticket = borrow(client, [1]).json()
    assert ticket["required_periods"][0]["from_ms"] == 1470
    assert ticket["required_periods"][0]["to_ms"] == 1480


def test_insufficient_coverage_lists_gaps_and_holds_nothing(client):
    put_sync(client)
    make_handover(client, 1470, 1480, 5470)
    make_handover(client, 2470, 2480, 6470)
    register(client, [("C1", [(1000, 1600)]), ("C2", [(2000, 2300)])])
    r = borrow(client, [1, 2])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "insufficient_coverage"
    assert body["gaps"] == [
        {"handover_id": 2, "missing": [{"from_ms": 2470, "to_ms": 2480}]}
    ]
    # Nothing was created and no card is held.
    assert client.get("/api/tickets").json()["tickets"] == []
    cards = client.get("/api/review-cards").json()["cards"]
    assert all(c["loaned_to_ticket_id"] is None for c in cards)


def test_card_with_a_hole_cannot_cover_a_straddling_period(client):
    put_sync(client)
    make_handover(client, 1470, 1480, 5470)
    # One card with two disjoint segments that skip the required period.
    register(client, [("C1", [(1000, 1400), (1500, 1700)])])
    body = borrow(client, [1]).json()
    assert body["status"] == "insufficient_coverage"
    # The hole [1401, 1499] is reported clipped to the required period.
    assert body["gaps"][0]["missing"] == [{"from_ms": 1470, "to_ms": 1480}]
    assert body["gaps"][0]["handover_id"] == 1


def test_joint_cover_across_two_cards_is_accepted(client):
    put_sync(client)
    make_handover(client, 1470, 1480, 5470)
    register(client, [("C1", [(1400, 1474)]), ("C2", [(1475, 1500)])])
    r = borrow(client, [1])
    assert r.status_code == 201, r.text
    assert ticket_card_nos(client, r.json()) == ["C1", "C2"]


def test_borrow_without_sync_points_conflicts(client):
    make_handover(client, 1470, 1480, 5470)
    register(client, [("C1", [(0, 10000)])])
    r = borrow(client, [1])
    assert r.status_code == 409
    assert "对时点" in r.json()["detail"]


def test_borrow_unknown_handover_404(client):
    put_sync(client)
    register(client, [("C1", [(0, 10000)])])
    assert borrow(client, [1]).status_code == 404
    assert borrow(client, [999]).status_code == 404


def test_borrow_rejects_empty_list(client):
    assert borrow(client, []).status_code == 422


# -------------------------------------------------------------------- return


def test_return_frees_cards_for_another_ticket(client):
    put_sync(client)
    make_handover(client, 1470, 1480, 5470)
    register(client, [("C1", [(1000, 1600)])])
    first = borrow(client, [1]).json()
    assert first["status"] == "reserved"

    # While reserved, the only card is not idle: a second ticket cannot get it.
    second = borrow(client, [1]).json()
    assert second["status"] == "insufficient_coverage"

    r = client.post(f"/api/tickets/{first['id']}/return")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "returned"
    assert r.json()["returned_at"] is not None

    third = borrow(client, [1])
    assert third.status_code == 201, third.text
    assert third.json()["id"] != first["id"]
    assert ticket_card_nos(client, third.json()) == ["C1"]


def test_double_return_conflicts(client):
    put_sync(client)
    make_handover(client, 1470, 1480, 5470)
    register(client, [("C1", [(1000, 1600)])])
    ticket = borrow(client, [1]).json()
    assert client.post(f"/api/tickets/{ticket['id']}/return").status_code == 200
    assert client.post(f"/api/tickets/{ticket['id']}/return").status_code == 409


def test_return_unknown_ticket_404(client):
    assert client.post("/api/tickets/999/return").status_code == 404


def test_get_and_list_tickets(client):
    put_sync(client)
    make_handover(client, 1470, 1480, 5470)
    register(client, [("C1", [(1000, 1600)])])
    created = borrow(client, [1]).json()
    assert client.get(f"/api/tickets/{created['id']}").json() == created
    assert (
        len(client.get("/api/tickets").json()["tickets"]) == 1
    )
    assert client.get("/api/tickets/999").status_code == 404


# ----------------------------------------------------- two tickets competing


def test_two_tickets_never_share_a_card(client):
    put_sync(client)
    make_handover(client, 1470, 1480, 5470)  # needs [1470, 1480]
    # C1 covers the first handover only; both tickets would want it.
    register(client, [("C1", [(1000, 1600)]), ("C2", [(1000, 1600)])])
    t1 = borrow(client, [1]).json()
    t2 = borrow(client, [1]).json()
    assert t1["status"] == "reserved" and t2["status"] == "reserved"
    assert ticket_card_nos(client, t1) == ["C1"]
    assert ticket_card_nos(client, t2) == ["C2"]
    assert t1["cards"][0]["card_id"] != t2["cards"][0]["card_id"]

    # A third ticket has no idle card left.
    assert borrow(client, [1]).json()["status"] == "insufficient_coverage"


def test_borrow_uses_offset_committed_at_write_time(client):
    put_sync(client, [(1000, 1010, 5000), (2000, 2010, 6000)])  # delta [3990, 4000]
    make_handover(client, 1400, 1700, 5470)
    register(client, [("C1", [(1450, 1550)]), ("C2", [(1000, 2000)])])
    # possible = [1470, 1480] -> C1 matches, but C2 also works; minimum is 1.
    ticket = borrow(client, [1]).json()
    assert ticket["required_periods"][0] == {
        "handover_id": 1,
        "from_ms": 1470,
        "to_ms": 1480,
    }
    assert ticket_card_nos(client, ticket) == ["C1"]

    # Correct the sync points: delta [3960, 3965] -> possible [1505, 1510].
    put_sync(client, [(1035, 1040, 5000), (2035, 2040, 6000)])
    client.post(f"/api/tickets/{ticket['id']}/return")
    ticket2 = borrow(client, [1]).json()
    assert ticket2["required_periods"][0] == {
        "handover_id": 1,
        "from_ms": 1505,
        "to_ms": 1510,
    }
    # C1 [1450,1550] and C2 [1000,2000] both cover; minimum one card, C1 wins.
    assert ticket_card_nos(client, ticket2) == ["C1"]


def test_docs_served_with_new_routes(client):
    spec = client.get("/openapi.json").json()
    for path in ("/api/review-cards", "/api/tickets", "/api/tickets/{ticket_id}/return"):
        assert path in spec["paths"]
