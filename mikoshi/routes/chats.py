import asyncio
import json
import logging
from dataclasses import asdict
from typing import AsyncGenerator, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from mikoshi.agents.manager import AgentManager
from mikoshi.agents.streaming import STREAM_DONE, StreamEvent, error_event
from mikoshi.db.db import Database
from mikoshi.routes.schemas import serialize_chat
from mikoshi.tasks import create_background_task

logger = logging.getLogger(__name__)


class StreamHub:
    """Fan-out for one agent turn's SSE events.

    Retains every event for the hub's lifetime and replays the full
    history to each new subscriber, so a mid-run reconnect (GET
    /chats/{id}/stream) receives everything emitted so far — not just what
    accumulated while nobody was subscribed. Replay is idempotent on the
    client: message events are upserted by id.
    """

    def __init__(self):
        self._subscribers: list[asyncio.Queue] = []
        self._history: list = []

    def subscribe(self) -> asyncio.Queue:
        q = asyncio.Queue()
        for event in self._history:
            q.put_nowait(event)
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue):
        try:
            self._subscribers.remove(q)
        except ValueError:
            pass

    async def put(self, event):
        self._history.append(event)
        for q in self._subscribers:
            await q.put(event)


_active_streams: Dict[str, StreamHub] = {}


async def _run_with_done_guard(coro, hub: StreamHub, chat_id: str):
    try:
        await coro
    except asyncio.CancelledError:
        logger.warning("chat_id=%s stream task cancelled", chat_id)
        raise
    except Exception as e:
        logger.error(
            "chat_id=%s stream task failed outside _loop: %s", chat_id, e, exc_info=True
        )
        await hub.put(error_event(str(e)))
    finally:
        await hub.put(STREAM_DONE)
        _active_streams.pop(chat_id, None)
        logger.debug("chat_id=%s done guard fired", chat_id)


async def _subscribe_event_stream(
    hub: StreamHub, chat_id: str
) -> AsyncGenerator[str, None]:
    queue = hub.subscribe()
    try:
        while True:
            try:
                event: StreamEvent = await asyncio.wait_for(queue.get(), timeout=15)
            except asyncio.TimeoutError:
                yield ": ping\n\n"
                continue
            logger.debug("chat_id=%s SSE event: type=%s", chat_id, event.type)
            yield f"data: {json.dumps(asdict(event))}\n\n"
            if event.type == "done":
                logger.debug("chat_id=%s SSE stream complete", chat_id)
                break
    except GeneratorExit:
        logger.debug("chat_id=%s SSE client disconnected", chat_id)
        raise
    finally:
        hub.unsubscribe(queue)


def _run_agent_stream(chat_id: str, agent_manager: AgentManager, coro_factory):
    if chat_id in _active_streams:
        raise HTTPException(
            status_code=409, detail="Agent is already processing a message"
        )

    try:
        agent = agent_manager.get(chat_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))

    hub = StreamHub()
    _active_streams[chat_id] = hub
    create_background_task(
        _run_with_done_guard(coro_factory(agent, hub), hub, chat_id),
        name=f"agent-stream-{chat_id}",
    )
    return StreamingResponse(
        _subscribe_event_stream(hub, chat_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _ensure_no_active_stream(chat_id: str):
    """Reject chat mutations that would pull the rug from a running agent."""
    if chat_id in _active_streams:
        raise HTTPException(
            status_code=409, detail="Agent is currently processing a message"
        )


def ensure_no_active_stream_for_workspace(database: Database, workspace_id: str):
    """Reject workspace deletion while any of its chats is streaming."""
    for chat_id in _active_streams:
        chat = database.get_chat(chat_id)
        if chat and chat.workspace_id == workspace_id:
            raise HTTPException(
                status_code=409,
                detail="Agent is currently processing a message in one of this workspace's chats",
            )


def _collect_message_files(database, messages) -> dict:
    all_file_ids = []
    for msg in messages:
        if msg.file_ids:
            all_file_ids.extend(json.loads(msg.file_ids))
    return database.get_files(all_file_ids)


def _create_agent_with_compensation(
    agent_manager: AgentManager, database, chat_id: str, config: dict
):
    """Create the agent for a freshly created chat row, deleting the chat
    again if hydration fails so no half-configured chat survives."""
    try:
        agent_manager.create(chat_id=chat_id, config=config)
    except ValueError as e:
        database.delete_chat(chat_id)
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        database.delete_chat(chat_id)
        logger.exception("Failed to create agent for chat %s", chat_id)
        raise HTTPException(status_code=500, detail="Failed to create agent")


router = APIRouter()


class ModelParams(BaseModel):
    max_iterations: Optional[int] = 5
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None


class ChatConfig(BaseModel):
    model: str
    system_prompt: Optional[str] = None
    tool_servers: Optional[List[str]] = None
    model_params: Optional[ModelParams] = None


class CreateChatRequest(BaseModel):
    title: Optional[str] = "Untitled Chat"
    workspace_id: Optional[str] = None
    config: ChatConfig


class UpdateChatRequest(BaseModel):
    title: Optional[str] = None
    config: Optional[ChatConfig] = None


class SendMessageRequest(BaseModel):
    message: str
    file_ids: Optional[List[str]] = None


class BranchChatRequest(BaseModel):
    message_id: str
    title: Optional[str] = None


class EditLastMessageRequest(BaseModel):
    message: str


@router.post("/chats")
async def create_chat(request: Request, body: CreateChatRequest):
    database = request.app.state.database
    agent_manager: AgentManager = request.app.state.agent_manager

    chat = database.create_chat(title=body.title, workspace_id=body.workspace_id)

    _create_agent_with_compensation(
        agent_manager, database, chat.id, body.config.model_dump()
    )

    updated_chat = database.get_chat(chat.id)
    return serialize_chat(updated_chat)


@router.get("/chats")
async def list_chats(
    request: Request,
    limit: int = 20,
    offset: int = 0,
    workspace_id: Optional[str] = None,
):
    database = request.app.state.database
    chats = database.list_chats(limit=limit, offset=offset, workspace_id=workspace_id)
    return {"chats": [serialize_chat(chat) for chat in chats]}


@router.get("/chats/{chat_id}")
async def get_chat(request: Request, chat_id: str):
    database = request.app.state.database
    chat = database.get_chat(chat_id)
    if not chat:
        raise HTTPException(status_code=404, detail=f"Chat '{chat_id}' not found")

    messages = database.get_chat_history(chat_id)
    files_by_id = _collect_message_files(database, messages)
    return serialize_chat(chat, messages=messages, files_by_id=files_by_id)


@router.get("/chats/{chat_id}/title")
async def get_chat_title(request: Request, chat_id: str):
    database = request.app.state.database
    chat = database.get_chat(chat_id)
    if not chat:
        raise HTTPException(status_code=404, detail=f"Chat '{chat_id}' not found")
    return {"chat_id": chat.id, "title": chat.title}


@router.delete("/chats/{chat_id}")
async def delete_chat(request: Request, chat_id: str):
    database = request.app.state.database
    agent_manager: AgentManager = request.app.state.agent_manager

    chat = database.get_chat(chat_id)
    if not chat:
        raise HTTPException(status_code=404, detail=f"Chat '{chat_id}' not found")

    # Deleting the chat mid-stream would leave the agent running against
    # dangling DB rows.
    _ensure_no_active_stream(chat_id)

    agent_manager.remove(chat_id)
    database.delete_chat(chat_id)
    return {"success": True}


@router.patch("/chats/{chat_id}")
async def update_chat(request: Request, chat_id: str, body: UpdateChatRequest):
    database = request.app.state.database
    agent_manager: AgentManager = request.app.state.agent_manager

    chat = database.get_chat(chat_id)
    if not chat:
        raise HTTPException(status_code=404, detail=f"Chat '{chat_id}' not found")

    update_kwargs = {}
    if body.title is not None:
        update_kwargs["title"] = body.title

    if body.config:
        # Recreating the agent mid-stream (new model/tool config) would
        # mutate the chat underneath the running agent.
        _ensure_no_active_stream(chat_id)
        try:
            agent_manager.remove(chat_id)
            agent_manager.create(chat_id=chat_id, config=body.config.model_dump())
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception:
            logger.exception("Failed to update agent for chat %s", chat_id)
            raise HTTPException(status_code=500, detail="Failed to update agent")

    updated_chat = database.update_chat(chat_id, **update_kwargs)
    if not updated_chat:
        raise HTTPException(status_code=404, detail=f"Chat '{chat_id}' not found")
    return serialize_chat(updated_chat)


@router.post("/chats/{chat_id}/branch")
async def branch_chat(request: Request, chat_id: str, body: BranchChatRequest):
    database = request.app.state.database
    agent_manager: AgentManager = request.app.state.agent_manager

    source_chat = database.get_chat(chat_id)
    if not source_chat:
        raise HTTPException(status_code=404, detail=f"Chat '{chat_id}' not found")

    branched_chat = database.branch_chat(
        source_chat_id=chat_id, up_to_message_id=body.message_id, new_title=body.title
    )

    if not branched_chat:
        raise HTTPException(
            status_code=400,
            detail=f"Failed to branch chat. Message '{body.message_id}' may not exist in chat '{chat_id}'.",
        )

    try:
        config = database.get_chat_config(branched_chat.id)
    except Exception:
        database.delete_chat(branched_chat.id)
        logger.exception("Failed to read config for branch %s", branched_chat.id)
        raise HTTPException(status_code=500, detail="Failed to create agent for branch")

    _create_agent_with_compensation(
        agent_manager, database, branched_chat.id, config
    )

    messages = database.get_chat_history(branched_chat.id)
    files_by_id = _collect_message_files(database, messages)
    return serialize_chat(branched_chat, messages=messages, files_by_id=files_by_id)


@router.get("/chats/{chat_id}/stream-status")
async def get_stream_status(request: Request, chat_id: str):
    return {"active": chat_id in _active_streams}


@router.get("/chats/{chat_id}/stream")
async def subscribe_stream(request: Request, chat_id: str):
    hub = _active_streams.get(chat_id)
    if not hub:
        raise HTTPException(status_code=404, detail="No active stream")
    return StreamingResponse(
        _subscribe_event_stream(hub, chat_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/chats/{chat_id}/messages")
async def send_message(request: Request, chat_id: str, body: SendMessageRequest):
    agent_manager: AgentManager = request.app.state.agent_manager
    return _run_agent_stream(
        chat_id,
        agent_manager,
        lambda agent, q: agent.chat(
            message=body.message, queue=q, file_ids=body.file_ids
        ),
    )


@router.post("/chats/{chat_id}/retry")
async def retry_message(request: Request, chat_id: str):
    agent_manager: AgentManager = request.app.state.agent_manager
    return _run_agent_stream(
        chat_id,
        agent_manager,
        lambda agent, q: agent.retry(queue=q),
    )


@router.post("/chats/{chat_id}/edit")
async def edit_last_user_message(
    request: Request, chat_id: str, body: EditLastMessageRequest
):
    agent_manager: AgentManager = request.app.state.agent_manager
    return _run_agent_stream(
        chat_id,
        agent_manager,
        lambda agent, q: agent.edit(new_message=body.message, queue=q),
    )
