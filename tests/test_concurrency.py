"""Concurrency tests: correction vs publication, and spectator consistency.

These use real threads against a real SQLite file.  The invariant under test:

* A publication's stored evidence is always the sync group committed at the
  moment the publication was written.  It can never be signed against a group
  that a concurrent correction replaced.
* A correction and any retraction it triggers commit atomically, so a spectator
  read never sees a retracted verdict still marked active, nor a corrected
  evidence set alongside a stale active announcement.
* No interleaving leaves two active publications for one handover.
"""

import os
import sqlite3
import tempfile
import threading

import pytest
from fastapi.testclient import TestClient

from app.main import create_app

# Sync groups whose honest evidence supports an in-zone verdict.
GROUP_A = [(1000, 1010, 5000), (2000, 2010, 6000)]   # delta [3990, 4000]
# A corrected group that pushes the possible pass time out of the zone.
GROUP_B = [(1035, 1040, 5000), (2035, 2040, 6000)]   # delta [3960, 3965]


@pytest.fixture()
def db_path():
    return os.path.join(tempfile.mkdtemp(), "relay.db")


@pytest.fixture()
def client(db_path):
    app = create_app(db_path)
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


def handover(client):
    r = client.post(
        "/api/handovers",
        json={
            "label": "并发",
            "zone_a_from_ms": 1470,
            "zone_a_to_ms": 1480,
            "handover_b_ms": 5470,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["handover"]


def active_publications(db_path):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(
            "SELECT handover_id, COUNT(*) FROM publication "
            "WHERE status = 'active' GROUP BY handover_id"
        ).fetchall()
    finally:
        conn.close()


def all_publications(db_path):
    conn = sqlite3.connect(db_path)
    try:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute("SELECT * FROM publication").fetchall()]
    finally:
        conn.close()


def test_publish_versus_correction_race(client, db_path):
    """Hammer publish and whole-group correction at the same time."""

    put_sync(client, GROUP_A)
    h = handover(client)
    hid = h["id"]

    start = threading.Barrier(8)
    errors: list[str] = []

    def do_publish():
        start.wait()
        r = client.post(f"/api/handovers/{hid}/publication")
        if r.status_code not in (201, 409):
            errors.append(f"publish -> {r.status_code} {r.text}")

    def do_correct(group):
        start.wait()
        r = put_sync(client, group)
        if r.status_code != 200:
            errors.append(f"correct -> {r.status_code} {r.text}")

    threads = []
    for _ in range(8):
        threads.append(threading.Thread(target=do_publish))
        threads.append(threading.Thread(target=do_correct, args=(GROUP_B,)))
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []

    # Never two active publications for one handover.
    for _, count in active_publications(db_path):
        assert count == 1

    # Every publication's stored evidence is internally consistent, and its
    # verdict matches that evidence exactly.
    import json

    for pub in all_publications(db_path):
        ev = json.loads(pub["evidence_json"])
        points = ev["sync_points"]
        lo, hi = ev["offset_from_ms"], ev["offset_to_ms"]
        # The stored offset must be the true intersection of the stored points.
        expected_lo = max(p["b_ms"] - p["a_to_ms"] for p in points)
        expected_hi = min(p["b_ms"] - p["a_from_ms"] for p in points)
        assert (lo, hi) == (expected_lo, expected_hi)
        possible_lo = 5470 - hi
        possible_hi = 5470 - lo
        if pub["verdict"] == "in_zone":
            assert possible_lo >= 1470 and possible_hi <= 1480
        else:
            assert possible_hi < 1470 or possible_lo > 1480


def test_spectator_never_sees_stale_active_after_correction(client, db_path):
    """A correction's retraction is committed in the same transaction."""

    put_sync(client, GROUP_A)
    hid = handover(client)["id"]
    assert client.post(f"/api/handovers/{hid}/publication").status_code == 201

    stop = threading.Event()
    violations: list[str] = []

    def watch():
        # `/api/handovers/{id}` is read from a single committed snapshot, so it
        # returns the current evidence and the active publication together.  The
        # invariant: any active announcement must still be supported by that
        # same snapshot's evidence.  A stale active announcement -- one whose
        # verdict the committed evidence no longer forces -- is a violation.
        while not stop.is_set():
            view = client.get(f"/api/handovers/{hid}").json()
            active = view["active_publication"]
            if active is not None:
                if not view["publishable"] or view["verdict"] != active["verdict"]:
                    violations.append(
                        f"stale active rev {active['revision']}: "
                        f"announced {active['verdict']} but evidence says "
                        f"{view['verdict']} ({view['pending_reason']})"
                    )
            else:
                # No active publication: the spectator view must agree.
                ann = client.get("/api/public/announcements").json()["announcements"]
                if any(a["handover_id"] == hid for a in ann):
                    violations.append("spectator shows an announcement that is gone")

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        for _ in range(30):
            put_sync(client, GROUP_B)
            put_sync(client, GROUP_A)
    finally:
        stop.set()
        watcher.join()

    assert violations == []

    # Whatever the final evidence, at most one active publication survives and
    # it must agree with the committed evidence.
    final_group = client.get("/api/sync-points").json()
    active = client.get(f"/api/handovers/{hid}/publications").json()["publications"]
    actives = [p for p in active if p["status"] == "active"]
    assert len(actives) <= 1
    if actives:
        offset = final_group["offset"]
        assert actives[0]["evidence"]["offset_from_ms"] == offset["from_ms"]
        assert actives[0]["evidence"]["offset_to_ms"] == offset["to_ms"]


def test_concurrent_publishes_yield_single_active(client, db_path):
    put_sync(client, GROUP_A)
    hid = handover(client)["id"]

    barrier = threading.Barrier(10)
    codes: list[int] = []
    lock = threading.Lock()

    def attempt():
        barrier.wait()
        r = client.post(f"/api/handovers/{hid}/publication")
        with lock:
            codes.append(r.status_code)

    threads = [threading.Thread(target=attempt) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert codes.count(201) == 1
    assert codes.count(409) == 9
    assert active_publications(db_path) == [(hid, 1)]
