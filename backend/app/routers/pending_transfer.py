"""待转接办理单专用接口：登记保留、接单通知、确认接手、重试、过期重领、改判与容量。

通用资源接口 ``/api/pending_transfer`` 仍由 resource 路由按模块分派到同一个
``PendingTransferService``；本路由提供 Q6/Q7 场景所需的细粒度工作流动作。
所有业务冲突都以 ``{ok: false, code, message, ...}`` 返回（HTTP 200），
与仓库既有动作接口契约保持一致；只有资源不存在的查询返回 404。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from app.services.pending_transfer import PendingTransferService

router = APIRouter(prefix="/api", tags=["待转接办理单"])

transfer_service = PendingTransferService()


async def _body(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _page_params(page: int, size: int) -> tuple[int, int]:
    return max(1, page), min(max(1, size), 200)


# --------------------------------------------------------------------------- #
# 办理单列表与登记
# --------------------------------------------------------------------------- #
@router.get("/pending-transfers/transferred")
def list_transferred(
    keyword: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    """已转接记录：保留原主题与等候来历（改判不抹原份派单）。"""
    page, size = _page_params(page, size)
    items, total = transfer_service.list_transferred(keyword=keyword, page=page, size=size)
    return {"items": items, "total": total, "page": page, "size": size}


@router.get("/pending-transfers")
def list_pending_transfers(
    status: str | None = Query(default=None),
    topic: str | None = Query(default=None),
    skill: str | None = Query(default=None),
    ref: str | None = Query(default=None),
    agent: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    page, size = _page_params(page, size)
    items, total = transfer_service.list_orders(
        status=status, topic=topic, skill=skill, ref=ref, agent=agent,
        keyword=keyword, page=page, size=size,
    )
    return {"items": items, "total": total, "page": page, "size": size}


@router.post("/pending-transfers")
async def create_pending_transfer(request: Request) -> dict[str, Any]:
    data = await _body(request)
    idempotency_key = data.pop("idempotency_key", None) or data.pop("幂等键", None)
    now = data.pop("now", None)
    order, missing = transfer_service.create_order(
        data, idempotency_key=idempotency_key, now=now,
    )
    if missing:
        return {"ok": False, "code": "VALIDATION",
                "message": f"缺少必填字段：{'、'.join(missing)}", "entry": None}
    return {"ok": True, "code": "CREATED",
            "message": f"待转接办理单 {order['受理编号']} 已保留办理",
            "entry": order, "order": order}


@router.get("/pending-transfers/{ref}")
def get_pending_transfer(ref: str) -> dict[str, Any]:
    order = transfer_service.get_order(ref)
    if order is None:
        raise HTTPException(status_code=404, detail=f"待转接办理单 {ref} 不存在")
    return order


@router.get("/pending-transfers/{ref}/location")
def locate_pending_transfer(ref: str, now: str | None = Query(default=None)) -> dict[str, Any]:
    result = transfer_service.locate(ref, now=now)
    if not result.get("ok") and result.get("code") == "NOT_FOUND":
        raise HTTPException(status_code=404, detail=result["message"])
    return result


@router.get("/pending-transfers/{ref}/capacity")
def order_capacity(ref: str, now: str | None = Query(default=None)) -> dict[str, Any]:
    capacity_view = transfer_service.order_capacity(ref, now=now)
    if capacity_view is None:
        raise HTTPException(status_code=404, detail=f"待转接办理单 {ref} 不存在")
    return capacity_view


# --------------------------------------------------------------------------- #
# 调度动作
# --------------------------------------------------------------------------- #
@router.post("/pending-transfers/{ref}/dispatch")
async def dispatch_transfer(ref: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    return transfer_service.dispatch(
        ref,
        agent_ref=data.get("agent_ref") or data.get("坐席id") or data.get("坐席姓名"),
        channel=str(data.get("channel") or data.get("渠道") or "工作台转接"),
        channel_key=str(data.get("channel_key") or "dispatch"),
        operator=str(data.get("operator") or data.get("调度人") or ""),
        ttl_seconds=data.get("ttl_seconds") or data.get("超时秒数"),
        idempotency_key=data.get("idempotency_key") or data.get("幂等键"),
        now=data.get("now"),
    )


@router.post("/pending-transfers/{ref}/auto-dispatch")
async def auto_dispatch_transfer(ref: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    return transfer_service.auto_dispatch(
        ref,
        ttl_seconds=data.get("ttl_seconds") or data.get("超时秒数"),
        idempotency_key=data.get("idempotency_key"),
        now=data.get("now"),
    )


@router.post("/pending-transfers/{ref}/manual-dispatch")
async def manual_dispatch_transfer(ref: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    return transfer_service.manual_dispatch(
        ref,
        agent_ref=data.get("agent_ref") or data.get("坐席id") or data.get("坐席姓名"),
        operator=str(data.get("operator") or data.get("调度人") or "主管"),
        ttl_seconds=data.get("ttl_seconds") or data.get("超时秒数"),
        idempotency_key=data.get("idempotency_key"),
        now=data.get("now"),
    )


@router.post("/pending-transfers/{ref}/retry")
async def retry_transfer(ref: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    return transfer_service.retry(
        ref,
        idempotency_key=data.get("idempotency_key") or data.get("幂等键"),
        now=data.get("now"),
    )


@router.post("/pending-transfers/{ref}/confirm")
async def confirm_transfer(ref: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    return transfer_service.confirm(
        ref,
        request_id=data.get("request_id") or data.get("请求id"),
        agent_ref=data.get("agent_ref") or data.get("坐席id"),
        confirm_by=data.get("confirm_by") or data.get("确认人") or data.get("坐席姓名"),
        now=data.get("now"),
    )


@router.post("/pending-transfers/{ref}/reclaim")
async def reclaim_transfer(ref: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    return transfer_service.reclaim(
        ref,
        agent_ref=data.get("agent_ref") or data.get("坐席id") or data.get("坐席姓名"),
        operator=str(data.get("operator") or data.get("调度人") or "值班员"),
        ttl_seconds=data.get("ttl_seconds") or data.get("超时秒数"),
        now=data.get("now"),
    )


@router.post("/pending-transfers/{ref}/expire")
async def expire_transfer(ref: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    if data.get("request_id") or data.get("请求id"):
        return transfer_service.expire_request(
            ref,
            request_id=data.get("request_id") or data.get("请求id"),
            now=data.get("now"),
        )
    return transfer_service.expire_due(order_ref=ref, now=data.get("now"))


@router.post("/pending-transfers/{ref}/readjudicate")
async def readjudicate_transfer(ref: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    return transfer_service.readjudicate(
        ref,
        new_topic=data.get("new_topic") or data.get("新主题") or data.get("人工判定"),
        review_label=data.get("review_label"),
        reviewer=str(data.get("reviewer") or data.get("复核人") or data.get("改判人") or ""),
        reason=str(data.get("reason") or data.get("修正原因") or data.get("改判原因") or ""),
        review_id=data.get("review_id") or data.get("关联复核id"),
        now=data.get("now"),
    )


@router.post("/pending-transfers/{ref}/delivery-fault")
async def delivery_fault(ref: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    return transfer_service.mark_delivery_fault(
        ref,
        fault=str(data.get("fault") or data.get("故障") or "回包中断"),
        request_id=data.get("request_id") or data.get("请求id"),
        reason=str(data.get("reason") or data.get("原因") or ""),
        now=data.get("now"),
    )


@router.post("/pending-transfers/{ref}/opened")
async def mark_opened(ref: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    return transfer_service.mark_opened(
        ref,
        request_id=data.get("request_id") or data.get("请求id"),
        now=data.get("now"),
    )


@router.post("/pending-transfers/{ref}/cancel")
async def cancel_transfer(ref: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    return transfer_service.cancel(ref, reason=str(data.get("reason") or data.get("原因") or ""),
                                   now=data.get("now"))


# --------------------------------------------------------------------------- #
# 坐席容量与上线触发
# --------------------------------------------------------------------------- #
@router.get("/agent-capacity")
def agent_capacity_board(skill: str | None = Query(default=None),
                         now: str | None = Query(default=None)) -> dict[str, Any]:
    items = transfer_service.agent_capacity_board(skill=skill, now=now)
    return {"ok": True, "items": items, "total": len(items)}


@router.get("/agents/{agent_ref}/capacity")
def agent_capacity(agent_ref: str, now: str | None = Query(default=None)) -> dict[str, Any]:
    capacity = transfer_service.agent_capacity(agent_ref, now=now)
    if capacity is None:
        raise HTTPException(status_code=404, detail=f"坐席 {agent_ref} 不存在")
    return {"ok": True, "capacity": capacity}


@router.post("/agents/{agent_ref}/status")
async def update_agent_status(agent_ref: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    status = str(data.get("在线状态") or data.get("status") or "").strip()
    return transfer_service.set_agent_status(agent_ref, status, now=data.get("now"))


@router.post("/agents/{agent_ref}/online")
async def agent_online(agent_ref: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    return transfer_service.on_agent_online(agent_ref, now=data.get("now"))
