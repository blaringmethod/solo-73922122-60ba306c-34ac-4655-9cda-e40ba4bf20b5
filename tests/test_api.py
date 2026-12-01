"""End-to-end API tests for the relay judging service."""

import os
import tempfile

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client():
    tmp = tempfile.mkdtemp()
    app = create_app(os.path.join(tmp, "relay.db"))
    with TestClient(app) as c:
        yield c


def put_sync(client, *points):
    return client.put(
        "/api/sync-points",
        json={
            "sync_points": [
                {"a_from_ms": a_from, "a_to_ms": a_to, "b_ms": b}
                for a_from, a_to, b in points
            ]
        },
    )


def make_handover(client, zone_from, zone_to, b_ms, label="交接"):
    return client.post(
        "/api/handovers",
        json={
            "label": label,
            "zone_a_from_ms": zone_from,
            "zone_a_to_ms": zone_to,
            "handover_b_ms": b_ms,
        },
    )


def publish(client, handover_id):
    return client.post(f"/api/handovers/{handover_id}/publication")


def announcements(client):
    return client.get("/api/public/announcements").json()["announcements"]


# ---------------------------------------------------------------- sync points


def test_sync_points_must_be_recorded_with_at_least_one(client):
    assert client.get("/api/sync-points").json()["sync_points"] == []
    r = client.put("/api/sync-points", json={"sync_points": []})
    assert r.status_code == 422


def test_sync_points_whole_group_replacement(client):
    put_sync(client, (1000, 1010, 5000), (2000, 2010, 6000))
    r = put_sync(client, (3000, 3005, 7000))
    assert r.status_code == 200
    body = r.json()
    assert len(body["sync_points"]) == 1
    assert body["offset"] == {"from_ms": 3995, "to_ms": 4000}
    assert client.get("/api/sync-points").json()["sync_points"] == body["sync_points"]


def test_inconsistent_sync_group_is_rejected_and_old_group_kept(client):
    put_sync(client, (1000, 1010, 5000))
    before = client.get("/api/sync-points").json()
    r = put_sync(client, (1000, 1010, 5000), (2000, 2010, 6100))
    assert r.status_code == 422
    assert "没有共同解" in r.json()["detail"]
    assert client.get("/api/sync-points").json() == before


def test_inverted_interval_rejected(client):
    r = client.put(
        "/api/sync-points",
        json={"sync_points": [{"a_from_ms": 10, "a_to_ms": 5, "b_ms": 1}]},
    )
    assert r.status_code == 422


def test_float_milliseconds_rejected(client):
    r = client.put(
        "/api/sync-points",
        json={"sync_points": [{"a_from_ms": 1.5, "a_to_ms": 2, "b_ms": 3}]},
    )
    assert r.status_code == 422


# ---------------------------------------------------------------- publishing


def test_publish_requires_sync_points(client):
    make_handover(client, 100, 200, 500)
    r = publish(client, 1)
    assert r.status_code == 409
    assert "对时点" in r.json()["detail"]


def test_publish_clean_in_zone_and_spectator_view(client):
    put_sync(client, (1000, 1010, 5000), (2000, 2010, 6000))
    make_handover(client, 1470, 1480, 5470, label="第1棒")
    r = publish(client, 1)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["verdict"] == "in_zone"
    assert body["status"] == "active"
    assert body["evidence"]["offset_from_ms"] == 3990
    assert body["evidence"]["offset_to_ms"] == 4000
    assert announcements(client) == [
        {
            "handover_id": 1,
            "label": "第1棒",
            "revision": 1,
            "verdict": "in_zone",
            "signed_at": body["signed_at"],
        }
    ]


def test_publish_clean_out_of_zone(client):
    put_sync(client, (1000, 1010, 5000))
    make_handover(client, 1400, 1440, 5470)  # possible = [1470, 1480]
    body = publish(client, 1).json()
    assert body["verdict"] == "out_of_zone"


def test_undetermined_handover_cannot_be_published(client):
    put_sync(client, (1000, 1010, 5000), (2000, 2010, 6000))
    make_handover(client, 1400, 1475, 5470)  # possible = [1470, 1480] straddles 1475
    r = publish(client, 1)
    assert r.status_code == 409
    assert "复核" in r.json()["detail"]
    assert announcements(client) == []


def test_double_publish_conflicts(client):
    put_sync(client, (1000, 1010, 5000), (2000, 2010, 6000))
    make_handover(client, 1470, 1480, 5470)
    assert publish(client, 1).status_code == 201
    assert publish(client, 1).status_code == 409


# ------------------------------------------------------ correction & retraction


def test_correction_that_flips_verdict_retracts_announcement(client):
    put_sync(client, (1000, 1010, 5000), (2000, 2010, 6000))  # delta [3990,4000]
    make_handover(client, 1470, 1480, 5470)  # possible [1470,1480]
    first = publish(client, 1).json()
    assert first["verdict"] == "in_zone"

    # New evidence: delta becomes [3960,3965] -> possible times [1505,1510]
    r = put_sync(client, (1035, 1040, 5000), (2035, 2040, 6000))
    assert r.status_code == 200, r.text
    auto = r.json()["retracted_publications"]
    assert len(auto) == 1
    assert auto[0]["handover_id"] == 1
    assert auto[0]["close_reason"] == "sync_points_corrected_verdict_changed"
    assert announcements(client) == []


def test_correction_to_undetermined_also_retracts(client):
    put_sync(client, (1000, 1010, 5000), (2000, 2010, 6000))  # delta [3990,4000]
    make_handover(client, 1470, 1480, 5470)
    publish(client, 1)
    # delta becomes [3985,4000] -> possible [1470,1485]: straddles zone end 1480
    r = put_sync(client, (1000, 1015, 5000), (2000, 2015, 6000))
    assert r.status_code == 200, r.text
    auto = r.json()["retracted_publications"]
    assert auto[0]["close_reason"] == "sync_points_corrected_verdict_undetermined"
    assert announcements(client) == []


def test_correction_that_keeps_same_verdict_keeps_announcement(client):
    put_sync(client, (1000, 1010, 5000), (2000, 2010, 6000))  # delta [3990,4000]
    make_handover(client, 1400, 1600, 5470)
    first = publish(client, 1).json()
    assert first["verdict"] == "in_zone"
    # offset now [3980,3990] -> possible [1480,1490], still inside [1400,1600]
    r = put_sync(client, (1010, 1020, 5000), (2010, 2020, 6000))
    assert r.json()["retracted_publications"] == []
    assert [a["revision"] for a in announcements(client)] == [1]


def test_reverting_sync_points_does_not_revive_announcement(client):
    put_sync(client, (1000, 1010, 5000), (2000, 2010, 6000))  # delta [3990,4000]
    make_handover(client, 1470, 1480, 5470)
    publish(client, 1)
    put_sync(client, (1035, 1040, 5000), (2035, 2040, 6000))  # delta [3960,3965]
    assert announcements(client) == []

    # Revert to the original evidence. The old verdict would be supported
    # again, but the signature is spent: it must not come back automatically.
    r = put_sync(client, (1000, 1010, 5000), (2000, 2010, 6000))
    assert r.json()["retracted_publications"] == []
    assert announcements(client) == []

    # A fresh signature is required.
    fresh = publish(client, 1)
    assert fresh.status_code == 201
    assert fresh.json()["revision"] == 2
    assert fresh.json()["verdict"] == "in_zone"
    assert [a["revision"] for a in announcements(client)] == [2]


def test_manual_retraction_then_republish(client):
    put_sync(client, (1000, 1010, 5000))
    make_handover(client, 1470, 1480, 5470)
    publish(client, 1)
    r = client.post(
        "/api/handovers/1/publication/retraction",
        json={"reason": "证据复核"},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "retracted"
    assert announcements(client) == []

    again = publish(client, 1)
    assert again.status_code == 201
    assert again.json()["revision"] == 2


def test_retraction_without_active_publication_conflicts(client):
    put_sync(client, (1000, 1010, 5000))
    make_handover(client, 1470, 1480, 5470)
    r = client.post("/api/handovers/1/publication/retraction", json={})
    assert r.status_code == 409


def test_optimistic_revision_guard(client):
    put_sync(client, (1000, 1010, 5000))
    make_handover(client, 1470, 1480, 5470)
    publish(client, 1)
    r = client.post(
        "/api/handovers/1/publication/retraction?expected_revision=99", json={}
    )
    assert r.status_code == 409
    assert announcements(client) != []


def test_retraction_audit_trail(client):
    put_sync(client, (1000, 1010, 5000), (2000, 2010, 6000))
    make_handover(client, 1470, 1480, 5470)
    publish(client, 1)
    put_sync(client, (1035, 1040, 5000), (2035, 2040, 6000))
    rows = client.get("/api/publications/retractions").json()["retractions"]
    assert len(rows) == 1
    assert rows[0]["revision"] == 1
    assert rows[0]["close_reason"] == "sync_points_corrected_verdict_changed"

    versions = client.get("/api/handovers/1/publications").json()["publications"]
    assert [v["revision"] for v in versions] == [1]
    assert versions[0]["status"] == "retracted"


def test_inconsistent_correction_does_not_retract(client):
    put_sync(client, (1000, 1010, 5000))
    make_handover(client, 1470, 1480, 5470)
    publish(client, 1)
    r = put_sync(client, (1000, 1010, 5000), (2000, 2010, 6100))
    assert r.status_code == 422
    # The rejected correction changed nothing; the announcement stands.
    assert [a["revision"] for a in announcements(client)] == [1]


def test_publish_uses_committed_evidence(client):
    put_sync(client, (1000, 1010, 5000), (2000, 2010, 6000))
    make_handover(client, 1470, 1480, 5470)
    body = publish(client, 1).json()
    stored = client.get("/api/sync-points").json()["sync_points"]
    evidence = body["evidence"]["sync_points"]
    assert [(p["a_from_ms"], p["a_to_ms"], p["b_ms"]) for p in evidence] == [
        (p["a_from_ms"], p["a_to_ms"], p["b_ms"]) for p in stored
    ]
    assert body["possible_from_ms"] == 1470
    assert body["possible_to_ms"] == 1480


def test_judgement_view_reports_pending_reason(client):
    put_sync(client, (1000, 1010, 5000), (2000, 2010, 6000))
    make_handover(client, 1400, 1475, 5470)
    body = client.get("/api/handovers/1").json()
    assert body["publishable"] is False
    assert body["pending_reason"] == "possible_times_straddle_zone_boundary"
    assert body["verdict"] is None


def test_unknown_handover_404(client):
    assert client.get("/api/handovers/999").status_code == 404
    assert publish(client, 999).status_code == 404


def test_docs_served(client):
    assert client.get("/docs").status_code == 200
    assert client.get("/openapi.json").status_code == 200
