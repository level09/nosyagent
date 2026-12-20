"""The signed-in user's memories: see, add, correct, confirm, forget."""

import json
import logging

from quart import Blueprint, Response, g, render_template, request
from quart_security import auth_required, current_user
from sqlalchemy import func, select
from stk.user.models import Activity

from nosy.memory.models import Memory

log = logging.getLogger(__name__)

bp_memory = Blueprint("memory", __name__)

PER_PAGE = 25


@bp_memory.before_request
@auth_required("session")
async def before_request():
    pass


async def _own(id):
    """The memory, only if it belongs to the signed-in user."""
    item = await g.db_session.get(Memory, id)
    return item if item and item.user_id == current_user.id else None


@bp_memory.get("/memories/")
async def memories_page():
    return await render_template("memory/index.html")


@bp_memory.get("/api/memories")
async def api_memories_list():
    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", PER_PAGE, type=int)
    search = request.args.get("search", "").strip()

    query = select(Memory).where(Memory.user_id == current_user.id)
    if search:
        query = query.where(Memory.content.ilike(f"%{search}%"))

    total = await g.db_session.scalar(
        select(func.count()).select_from(query.subquery())
    )
    result = await g.db_session.execute(
        query.order_by(Memory.updated_at.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    )
    items = [item.to_dict() for item in result.scalars().all()]

    return Response(
        json.dumps({"items": items, "total": total, "perPage": per_page}),
        content_type="application/json",
    )


@bp_memory.post("/api/memory/")
async def api_memory_create():
    data = (await request.json).get("item", {})
    if not (data.get("content") or "").strip():
        return {"message": "Content is required"}, 400
    item = await Memory(user_id=current_user.id, source="user").from_dict(data)
    item.verified = True
    g.db_session.add(item)
    try:
        await g.db_session.flush()
        # The audit entry names the row, never its text: a forgotten memory
        # must not live on in the activity log.
        await Activity.register(current_user.id, "Memory Create", {"id": item.id})
        await g.db_session.commit()
        return {"message": "Memory saved"}
    except Exception:
        await g.db_session.rollback()
        log.exception("Error creating memory")
        return {"message": "Error creating memory"}, 412


@bp_memory.post("/api/memory/<int:id>")
async def api_memory_update(id):
    item = await _own(id)
    if item is None:
        return {"message": "Memory not found"}, 404
    data = (await request.json).get("item", {})
    if "content" in data and not (data["content"] or "").strip():
        return {"message": "Content is required"}, 400
    try:
        await item.from_dict(data)
        item.verified = True  # an edit by the user is a confirmation
        await Activity.register(current_user.id, "Memory Update", {"id": item.id})
        await g.db_session.commit()
        return {"message": "Memory updated"}
    except Exception:
        await g.db_session.rollback()
        log.exception("Error updating memory")
        return {"message": "Error updating memory"}, 412


@bp_memory.route("/api/memory/<int:id>", methods=["DELETE"])
async def api_memory_delete(id):
    item = await _own(id)
    if item is None:
        return {"message": "Memory not found"}, 404
    try:
        await g.db_session.delete(item)
        await Activity.register(current_user.id, "Memory Delete", {"id": id})
        await g.db_session.commit()
        return {"message": "Memory forgotten"}
    except Exception:
        await g.db_session.rollback()
        log.exception("Error deleting memory")
        return {"message": "Error deleting memory"}, 412
