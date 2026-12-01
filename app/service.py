"""Application service: recording, correcting, publishing, retracting.

Concurrency contract
--------------------
* Every mutation runs inside a SQLite ``BEGIN IMMEDIATE`` transaction.  Writer
  transactions are serialised by SQLite itself, so a publish and a whole-group
  correction can never interleave.
* A publish reads sync points *inside* its writer transaction and evaluates
  them there.  The evidence that gets written with the signature is therefore
  the evidence committed at the moment the publication lands -- never a stale
  snapshot taken before a concurrent correction.  This is the "以落库时的证据
  为准" rule.
* A correction re-evaluates every active publication inside the same
  transaction and retracts those whose verdict is no longer forced.  The
  correction and the retraction commit atomically, so spectators never observe
  a stale active announcement alongside newer evidence.
* Nothing is ever re-published automatically.  Once retracted -- by correction
  or by the referee -- the publication is closed and a fresh signature is
  required.  Reverting the sync points to values that would have supported the
  old verdict does not revive it.
"""

from __future__ import annotations

import json
import sqlite3

from .db import RACE_ID, Database, utc_now
from .domain import (
    NO_COMMON_OFFSET,
    NO_SYNC_POINTS,
    Handover,
    NoCommonOffset,
    OffsetRange,
    SyncPoint,
    determine,
    solve_offset,
)


class ServiceError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


# ---------------------------------------------------------------- helpers


def _load_sync_points(conn: sqlite3.Connection) -> list[SyncPoint]:
    rows = conn.execute(
        "SELECT a_from_ms, a_to_ms, b_ms FROM sync_point "
        "WHERE race_id = ? ORDER BY position, id",
        (RACE_ID,),
    ).fetchall()
    return [SyncPoint(row["a_from_ms"], row["a_to_ms"], row["b_ms"]) for row in rows]


def _sync_point_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, position, a_from_ms, a_to_ms, b_ms FROM sync_point "
        "WHERE race_id = ? ORDER BY position, id",
        (RACE_ID,),
    ).fetchall()


def _current_offset(conn: sqlite3.Connection) -> tuple[OffsetRange | None, str | None]:
    points = _load_sync_points(conn)
    if not points:
        return None, NO_SYNC_POINTS
    try:
        return solve_offset(points), None
    except NoCommonOffset:
        # Stored state should never reach this: corrections without a common
        # solution are rejected.  Defensive handling keeps reads safe anyway.
        return None, NO_COMMON_OFFSET


def _load_handover_row(conn: sqlite3.Connection, handover_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM handover WHERE id = ? AND race_id = ?",
        (handover_id, RACE_ID),
    ).fetchone()
    if row is None:
        raise ServiceError(404, "交棒记录不存在")
    return row


def _handover_of(row: sqlite3.Row) -> Handover:
    return Handover(
        zone_a_from_ms=row["zone_a_from_ms"],
        zone_a_to_ms=row["zone_a_to_ms"],
        handover_b_ms=row["handover_b_ms"],
    )


def _publication_out(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    evidence = json.loads(row["evidence_json"])
    return {
        "handover_id": row["handover_id"],
        "revision": row["revision"],
        "status": row["status"],
        "verdict": row["verdict"],
        "possible_from_ms": row["possible_from_ms"],
        "possible_to_ms": row["possible_to_ms"],
        "signed_at": row["signed_at"],
        "evidence": evidence,
    }


def _active_publication(
    conn: sqlite3.Connection, handover_id: int
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM publication WHERE handover_id = ? AND status = 'active'",
        (handover_id,),
    ).fetchone()


def _judgement(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    offset, reason = _current_offset(conn)
    determination = determine(
        _handover_of(row), offset, unavailable_reason=reason or NO_SYNC_POINTS
    )
    active = _active_publication(conn, row["id"])
    recorded = conn.execute(
        "SELECT COUNT(*) AS n FROM sync_point WHERE race_id = ?", (RACE_ID,)
    ).fetchone()["n"]
    return {
        "handover": {
            "id": row["id"],
            "label": row["label"],
            "zone_a_from_ms": row["zone_a_from_ms"],
            "zone_a_to_ms": row["zone_a_to_ms"],
            "handover_b_ms": row["handover_b_ms"],
            "created_at": row["created_at"],
        },
        "sync_points_recorded": recorded,
        "offset": (
            None
            if offset is None
            else {"from_ms": offset.from_ms, "to_ms": offset.to_ms}
        ),
        "publishable": determination.publishable,
        "verdict": determination.verdict.value if determination.verdict else None,
        "pending_reason": determination.reason,
        "possible_handover_a_from_ms": determination.possible_handover_a_from_ms,
        "possible_handover_a_to_ms": determination.possible_handover_a_to_ms,
        "active_publication": (
            None if active is None else _publication_out(conn, active)
        ),
    }


# ---------------------------------------------------------------- commands


def replace_sync_points(db: Database, points: list[SyncPoint]) -> dict:
    """Record or whole-group correct the sync points.

    The group is validated *before* anything is written.  If no single offset
    satisfies every point the request is rejected and the stored group is left
    untouched ("无共同解就退回").
    """

    if not points:
        raise ServiceError(422, "至少需要一条对时点")

    try:
        solve_offset(points)
    except NoCommonOffset as exc:
        raise ServiceError(
            422,
            "这组对时点没有共同解，已退回，原记录未改动："
            f"需要时差同时落在 [{exc.lower_bound_ms}, {exc.upper_bound_ms}]，区间为空",
        ) from exc

    retracted: list[dict] = []
    with db.write_tx() as conn:
        conn.execute("DELETE FROM sync_point WHERE race_id = ?", (RACE_ID,))
        for position, point in enumerate(points):
            conn.execute(
                "INSERT INTO sync_point "
                "(race_id, position, a_from_ms, a_to_ms, b_ms) VALUES (?, ?, ?, ?, ?)",
                (
                    RACE_ID,
                    position,
                    point.a_from_ms,
                    point.a_to_ms,
                    point.b_ms,
                ),
            )
        stored_rows = _sync_point_rows(conn)

        offset, _ = _current_offset(conn)
        if offset is None:  # unreachable: the group was validated above
            raise ServiceError(500, "写入的对时点无法求解，事务已回滚")

        active_rows = conn.execute(
            "SELECT p.*, h.zone_a_from_ms, h.zone_a_to_ms, h.handover_b_ms "
            "FROM publication p JOIN handover h ON h.id = p.handover_id "
            "WHERE p.status = 'active'"
        ).fetchall()

        for pub in active_rows:
            determination = determine(
                Handover(
                    zone_a_from_ms=pub["zone_a_from_ms"],
                    zone_a_to_ms=pub["zone_a_to_ms"],
                    handover_b_ms=pub["handover_b_ms"],
                ),
                offset,
            )
            if (
                determination.verdict is not None
                and determination.verdict.value == pub["verdict"]
            ):
                continue  # same verdict still forced: announcement stands
            reason = (
                "sync_points_corrected_verdict_changed"
                if determination.verdict is not None
                else "sync_points_corrected_verdict_undetermined"
            )
            closed_at = utc_now()
            conn.execute(
                "UPDATE publication SET status = 'retracted', closed_at = ?, "
                "close_reason = ? WHERE id = ?",
                (closed_at, reason, pub["id"]),
            )
            retracted.append(
                {
                    "handover_id": pub["handover_id"],
                    "revision": pub["revision"],
                    "verdict": pub["verdict"],
                    "closed_at": closed_at,
                    "close_reason": reason,
                }
            )

    return {
        "sync_points": [_sync_point_row_out(row) for row in stored_rows],
        "offset": {"from_ms": offset.from_ms, "to_ms": offset.to_ms},
        "retracted_publications": retracted,
    }


def _sync_point_row_out(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "position": row["position"],
        "a_from_ms": row["a_from_ms"],
        "a_to_ms": row["a_to_ms"],
        "b_ms": row["b_ms"],
    }


def list_sync_points(db: Database) -> dict:
    with db.read_tx() as conn:
        rows = _sync_point_rows(conn)
        offset, reason = _current_offset(conn)
    return {
        "sync_points": [_sync_point_row_out(row) for row in rows],
        "offset": (
            None
            if offset is None
            else {"from_ms": offset.from_ms, "to_ms": offset.to_ms}
        ),
        "no_common_offset": (
            None
            if reason != NO_COMMON_OFFSET
            else {"reason": "这组对时点不存在共同解"}
        ),
    }


def create_handover(db: Database, handover: Handover, label: str) -> dict:
    with db.write_tx() as conn:
        cur = conn.execute(
            "INSERT INTO handover "
            "(race_id, label, zone_a_from_ms, zone_a_to_ms, handover_b_ms, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                RACE_ID,
                label,
                handover.zone_a_from_ms,
                handover.zone_a_to_ms,
                handover.handover_b_ms,
                utc_now(),
            ),
        )
        row = _load_handover_row(conn, int(cur.lastrowid))
        return _judgement(conn, row)


def list_handovers(db: Database) -> dict:
    with db.read_tx() as conn:
        rows = conn.execute(
            "SELECT * FROM handover WHERE race_id = ? ORDER BY id", (RACE_ID,)
        ).fetchall()
        return {"handovers": [_judgement(conn, row) for row in rows]}


def get_handover(db: Database, handover_id: int) -> dict:
    with db.read_tx() as conn:
        return _judgement(conn, _load_handover_row(conn, handover_id))


def publish(db: Database, handover_id: int) -> dict:
    """Sign and publish using the evidence committed at write time."""

    with db.write_tx() as conn:
        row = _load_handover_row(conn, handover_id)

        existing = _active_publication(conn, handover_id)
        if existing is not None:
            raise ServiceError(
                409,
                "该交棒已有生效公告；如需重新公布，请先撤下原公告",
            )

        points = _load_sync_points(conn)
        if not points:
            raise ServiceError(409, "尚未记录对时点，无法确定两机时差")
        try:
            offset = solve_offset(points)
        except NoCommonOffset as exc:
            raise ServiceError(
                409,
                "当前对时点没有共同解，无法公布："
                f"需要时差在 [{exc.lower_bound_ms}, {exc.upper_bound_ms}] 内，区间为空",
            ) from exc

        determination = determine(_handover_of(row), offset)
        if not determination.publishable:
            raise ServiceError(
                409,
                "可能的交棒时刻未能全部落在区内或全部落在区外，须人工复核，暂不可公布",
            )

        evidence = {
            "sync_points": [
                {
                    "id": sp_row["id"],
                    "position": sp_row["position"],
                    "a_from_ms": sp_row["a_from_ms"],
                    "a_to_ms": sp_row["a_to_ms"],
                    "b_ms": sp_row["b_ms"],
                }
                for sp_row in _sync_point_rows(conn)
            ],
            "offset_from_ms": offset.from_ms,
            "offset_to_ms": offset.to_ms,
        }

        revision = (
            conn.execute(
                "SELECT COALESCE(MAX(revision), 0) + 1 AS rev FROM publication "
                "WHERE handover_id = ?",
                (handover_id,),
            ).fetchone()["rev"]
        )
        signed_at = utc_now()
        cur = conn.execute(
            "INSERT INTO publication "
            "(handover_id, revision, status, verdict, evidence_json, "
            " possible_from_ms, possible_to_ms, signed_at) "
            "VALUES (?, ?, 'active', ?, ?, ?, ?, ?)",
            (
                handover_id,
                revision,
                determination.verdict.value,
                json.dumps(evidence, ensure_ascii=False, sort_keys=True),
                determination.possible_handover_a_from_ms,
                determination.possible_handover_a_to_ms,
                signed_at,
            ),
        )
        pub_row = conn.execute(
            "SELECT * FROM publication WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
        return _publication_out(conn, pub_row)


def retract(db: Database, handover_id: int, reason: str, expected_revision: int | None) -> dict:
    """Referee retracts the active publication (manual withdrawal)."""

    with db.write_tx() as conn:
        _load_handover_row(conn, handover_id)
        active = _active_publication(conn, handover_id)
        if active is None:
            raise ServiceError(409, "该交棒没有生效中的公告，无需撤回")
        if expected_revision is not None and active["revision"] != expected_revision:
            raise ServiceError(
                409,
                f"公告版本已变化（当前为第 {active['revision']} 版），请刷新后重试",
            )
        closed_at = utc_now()
        conn.execute(
            "UPDATE publication SET status = 'retracted', closed_at = ?, "
            "close_reason = ? WHERE id = ?",
            (closed_at, reason or "referee_retracted", active["id"]),
        )
        row = conn.execute(
            "SELECT * FROM publication WHERE id = ?", (active["id"],)
        ).fetchone()
        return {
            "handover_id": row["handover_id"],
            "revision": row["revision"],
            "status": row["status"],
            "verdict": row["verdict"],
            "signed_at": row["signed_at"],
            "closed_at": row["closed_at"],
            "close_reason": row["close_reason"],
        }


def list_publications(db: Database, handover_id: int) -> dict:
    with db.read_tx() as conn:
        _load_handover_row(conn, handover_id)
        rows = conn.execute(
            "SELECT * FROM publication WHERE handover_id = ? ORDER BY revision",
            (handover_id,),
        ).fetchall()
        return {"publications": [_publication_out(conn, row) for row in rows]}


def list_announcements(db: Database) -> dict:
    """Spectator view: active publications only, from one committed snapshot."""

    with db.read_tx() as conn:
        rows = conn.execute(
            "SELECT p.*, h.label FROM publication p "
            "JOIN handover h ON h.id = p.handover_id "
            "WHERE p.status = 'active' ORDER BY p.handover_id"
        ).fetchall()
        return {
            "announcements": [
                {
                    "handover_id": row["handover_id"],
                    "label": row["label"],
                    "revision": row["revision"],
                    "verdict": row["verdict"],
                    "signed_at": row["signed_at"],
                }
                for row in rows
            ]
        }
