"""偏差工作台路由：按来源可领的复核件查询、领取、偏差确认与退回更正。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from app.schemas import ActionResult, PageResult
from app.services.intake import intake_service

router = APIRouter(prefix="/api/intake", tags=["偏差工作台"])


class IntakeAction(BaseModel):
    team: str = ""
    reason: str | None = None


@router.get("/reviews", response_model=PageResult[dict])
def list_reviews(
    source: str | None = Query(default=None),
    status: str | None = Query(default=None),
    team: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> PageResult[dict]:
    items, total = intake_service.list_reviews(
        source=source, status=status, team=team, page=page, size=size)
    return PageResult(items=items, total=total, page=page, size=size)


@router.get("/reviews/{item_id}", response_model=dict)
def get_review(item_id: int) -> dict[str, Any]:
    detail = intake_service.get_review(item_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"复核件 {item_id} 不存在或已归档")
    return detail


def _reply(result: tuple[dict[str, Any] | None, str], success: str) -> ActionResult:
    item, message = result
    if item is None:
        return ActionResult(ok=False, message=message)
    return ActionResult(ok=True, message=success or message, entry=item)


@router.post("/reviews/{item_id}/claim", response_model=ActionResult)
def claim_review(item_id: int, payload: IntakeAction) -> ActionResult:
    item, message = intake_service.claim(item_id, (payload.team or "").strip())
    return _reply((item, message), message)


@router.post("/reviews/{item_id}/confirm", response_model=ActionResult)
def confirm_review(item_id: int, payload: IntakeAction) -> ActionResult:
    item, message = intake_service.confirm(item_id, (payload.team or "").strip())
    return _reply((item, message), message)


@router.post("/reviews/{item_id}/return", response_model=ActionResult)
def return_review(item_id: int, payload: IntakeAction) -> ActionResult:
    item, message = intake_service.return_review(
        item_id, (payload.team or "").strip(), payload.reason or "")
    return _reply((item, message), message)
