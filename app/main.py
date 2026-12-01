"""FastAPI application: relay baton-exchange judging.

Judge / referee endpoints live under ``/api``.  A read-only spectator view is
under ``/api/public``.  OpenAPI docs are served at ``/docs``.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Query, Request, status
from fastapi.responses import JSONResponse

from . import service
from .db import Database
from .schemas import (
    AnnouncementListOut,
    HandoverIn,
    HandoverJudgementOut,
    HandoverListOut,
    MaintenanceIn,
    PublicationListOut,
    PublicationOut,
    RetractionListOut,
    RetractionOut,
    SyncPointsOut,
    SyncPointsReplaceIn,
    SyncPointsReplaceOut,
)

TAGS = [
    {"name": "对时点", "description": "记录 / 整组更正两台相机之间的固定时差"},
    {"name": "交棒", "description": "记录每次交接，查看当前证据支持的判定"},
    {"name": "判定", "description": "裁判公布与撤回判定"},
    {"name": "观众查询", "description": "只读；只返回已提交的生效公告"},
]


def default_database_path() -> str:
    return os.environ.get("RELAY_DB_PATH", "data/relay.db")


def create_app(database_path: str | None = None) -> FastAPI:
    path = database_path or default_database_path()
    db = Database(path)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        db.init()
        yield

    app = FastAPI(
        title="接力赛交棒判定",
        version="1.0.0",
        description=(
            "两台相机时钟未对齐。以整数毫秒记录对时点，求出单一固定时差；"
            "只有当某次交棒的所有可能时刻全部落在区内、或全部落在区外时，"
            "裁判才能公布对应判定，否则待复核。\n\n"
            "**演示建议**：依次调用「记录对时点 → 记录交棒 → 公布判定」，"
            "再用「整组更正对时点」观察自动撤回，最后重新公布。"
        ),
        openapi_tags=TAGS,
        lifespan=lifespan,
    )
    app.state.db = db

    @app.exception_handler(service.ServiceError)
    async def _service_error(_: Request, exc: service.ServiceError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    # ------------------------------------------------------------ sync points

    @app.put(
        "/api/sync-points",
        response_model=SyncPointsReplaceOut,
        tags=["对时点"],
        summary="记录或整组更正对时点",
        description=(
            "提交的列表**整体替换**已有对时点（至少一条）。每条对时点给出同一"
            "闪光在 A 机上的时刻区间 [a_from_ms, a_to_ms]（含端点）与 B 机上的"
            "时刻 b_ms。仅当所有对时点存在同一固定时差时才接受；无共同解则返回 "
            "422 并原样保留旧记录。接受后会重新校验所有生效公告：判定仍成立的保留，"
            "不再成立或无法确定的立即在同一事务内撤回。"
        ),
    )
    def put_sync_points(payload: SyncPointsReplaceIn) -> dict:
        return service.replace_sync_points(db, payload.to_domain())

    @app.get(
        "/api/sync-points",
        response_model=SyncPointsOut,
        tags=["对时点"],
        summary="查看已记录的对时点与可行时差范围",
    )
    def get_sync_points() -> dict:
        return service.list_sync_points(db)

    # -------------------------------------------------------------- handovers

    @app.post(
        "/api/handovers",
        response_model=HandoverJudgementOut,
        status_code=status.HTTP_201_CREATED,
        tags=["交棒"],
        summary="记录一次交接",
        description=(
            "填写 A 机拍到的区内时段 [zone_a_from_ms, zone_a_to_ms]（含端点）"
            "与 B 机拍到的交棒时刻 handover_b_ms。返回当前证据下可公布与否。"
        ),
    )
    def post_handover(payload: HandoverIn) -> dict:
        return service.create_handover(db, payload.to_domain(), payload.label)

    @app.get(
        "/api/handovers",
        response_model=HandoverListOut,
        tags=["交棒"],
        summary="列出所有交接及各自当前判定",
    )
    def get_handovers() -> dict:
        return service.list_handovers(db)

    @app.get(
        "/api/handovers/{handover_id}",
        response_model=HandoverJudgementOut,
        tags=["交棒"],
        summary="查看单次交接的当前判定",
    )
    def get_handover(handover_id: int) -> dict:
        return service.get_handover(db, handover_id)

    @app.get(
        "/api/handovers/{handover_id}/publications",
        response_model=PublicationListOut,
        tags=["判定"],
        summary="查看某次交接的全部公告版本（含已撤回）",
    )
    def get_publications(handover_id: int) -> dict:
        return service.list_publications(db, handover_id)

    # ------------------------------------------------------------- publishing

    @app.post(
        "/api/handovers/{handover_id}/publication",
        response_model=PublicationOut,
        status_code=status.HTTP_201_CREATED,
        tags=["判定"],
        summary="公布判定",
        description=(
            "在写事务内读取**落库时**的对时点作为证据，求可行时差范围并判断。"
            "只有当所有可能交棒时刻全部在区内、或全部在区外时才成功公布；"
            "否则返回 409 待复核。返回的 evidence 即本次签名所依据的证据。"
        ),
    )
    def publish(handover_id: int) -> dict:
        return service.publish(db, handover_id)

    @app.post(
        "/api/handovers/{handover_id}/publication/retraction",
        response_model=RetractionOut,
        tags=["判定"],
        summary="撤下（撤回）当前生效公告",
        description=(
            "裁判手动撤回。已被撤回的公告不会自动再生；如需再次公布必须重新签名。"
        ),
    )
    def retract(
        handover_id: int,
        payload: MaintenanceIn | None = None,
        expected_revision: int | None = Query(
            default=None,
            description="可选乐观锁：仅当当前生效公告为该版本时才撤回",
        ),
    ) -> dict:
        return service.retract(
            db,
            handover_id,
            payload.reason if payload else "",
            expected_revision,
        )

    @app.get(
        "/api/publications/retractions",
        response_model=RetractionListOut,
        tags=["判定"],
        summary="查看撤回记录（含更正触发的自动撤回）",
    )
    def get_retractions() -> dict:
        with db.read_tx() as conn:
            rows = conn.execute(
                "SELECT handover_id, revision, verdict, signed_at, closed_at, "
                "close_reason FROM publication WHERE status = 'retracted' "
                "ORDER BY closed_at DESC, id DESC"
            ).fetchall()
        return {
            "retractions": [
                {
                    "handover_id": row["handover_id"],
                    "revision": row["revision"],
                    "status": "retracted",
                    "verdict": row["verdict"],
                    "signed_at": row["signed_at"],
                    "closed_at": row["closed_at"],
                    "close_reason": row["close_reason"],
                }
                for row in rows
            ]
        }

    # ------------------------------------------------------------- spectators

    @app.get(
        "/api/public/announcements",
        response_model=AnnouncementListOut,
        tags=["观众查询"],
        summary="观众查询：按同一已提交状态返回生效公告",
        description=(
            "只读。仅返回标记为 active 的公告；更正或撤回一旦提交，此接口即不再返回"
            "旧公告。结果由单个已提交快照读出。"
        ),
    )
    def get_announcements() -> dict:
        return service.list_announcements(db)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict:
        return {"status": "ok"}

    return app


app = create_app()
