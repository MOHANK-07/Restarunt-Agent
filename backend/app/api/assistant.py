"""The assistant: one turn per request, on the caller's own session, and the draft order.

``POST /api/assistant/message`` takes a typed message or an explicit action.

- **Actions** (buttons) run the workflow directly: no classification, no model
  call, no AI message charged. Draft changes and service requests are replay-safe
  by the request key.
- **Messages** are admitted by ``UsageGuard`` first: message length, concurrency,
  duplicates (the request key, with the message and the cart), the per-address
  rate. When the session's AI messages or the day's provider calls are used up,
  the message still runs, without model calls (``execution.ai.available`` is
  false and says why): menu, kitchen, knowledge quotes, drafts and service
  requests keep working. A completed answer is stored and returned again for the
  same request key (``replayed``), up to 16 KiB.

The response reports what actually ran (``execution``): every node, tool and model
step with its status, and the provider calls that were sent. The same turn is
recorded, while it runs, as a run of the session's workflow history
(``/api/workflow``); a replayed message is recorded as a replay with no new work.
"""

import json
import logging
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Request
from pydantic import TypeAdapter, ValidationError
from pydantic.alias_generators import to_camel
from starlette.concurrency import run_in_threadpool

from app.api.deps import SessionTokenDep, SettingsDep, no_store
from app.api.sessions import session_errors
from app.client_address import client_address
from app.drafts import DraftRejected, DraftService, DraftView
from app.errors import MAX_ERROR_DETAILS, VALIDATION_ERROR_MESSAGE, ApiError
from app.llm.errors import AIError
from app.llm.usage import MAX_STORED_RESULT_BYTES
from app.orchestration import Orchestrator, TurnInProgress, TurnRequest, TurnResult
from app.orchestration.recommend import RecommendationData
from app.orchestration.tools import DraftData, OrdersData, ServiceData
from app.pricing import CartRequestLine
from app.schemas import (
    AIStatusResponse,
    AssistantAction,
    AssistantMessageRequest,
    AssistantMessageResponse,
    AssistantOrderStatusResponse,
    AssistantReplyResponse,
    ChoiceLineResponse,
    ChoiceResponse,
    CitationResponse,
    DraftLineResponse,
    DraftResponse,
    DraftSyncRequest,
    ErrorDetail,
    ErrorResponse,
    ExecutionResponse,
    ExecutionStepResponse,
    OrderStatusSummary,
    PendingReviewResponse,
    RecommendationResponse,
    ServiceClockResponse,
    ServiceRequestResponse,
    SuggestedActionResponse,
)
from app.seed import MENU_SEED

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/assistant", tags=["assistant"], dependencies=[Depends(no_store)])

_UNAVAILABLE = "The assistant is starting or temporarily unavailable. Try again shortly."
_ACTION = TypeAdapter(AssistantAction)
_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "`session_required` or `session_expired`."},
    409: {
        "model": ErrorResponse,
        "description": "`turn_in_progress`, `ai_request_in_progress`, `ai_request_key_conflict` "
        "(the key was used for another message or cart) or `ai_request_failed`.",
    },
    422: {"model": ErrorResponse, "description": "Invalid body, or `ai_message_invalid`."},
    429: {"model": ErrorResponse, "description": "`ai_rate_limited`; honour Retry-After."},
    503: {"model": ErrorResponse, "description": "`ai_busy`; honour Retry-After."},
}


def _orchestrator(request: Request) -> Orchestrator:
    orchestrator: Orchestrator | None = getattr(request.app.state, "orchestrator", None)
    if orchestrator is None:
        raise ApiError(503, "service_unavailable", _UNAVAILABLE)
    return orchestrator


OrchestratorDep = Annotated[Orchestrator, Depends(_orchestrator)]


def _turn(body: AssistantMessageRequest) -> dict[str, Any]:
    """The orchestrator's ``TurnRequest``: servings instead of quantities, snake_case."""
    turn: dict[str, Any] = {}
    if body.message is not None:
        turn["message"] = body.message
    if body.action is not None:
        action = body.action.model_dump(by_alias=False)
        if "items" in action:
            action["items"] = [
                {"food_id": item["food_id"], "servings": item["quantity"]}
                for item in action["items"]
            ]
        if "quantity" in action:
            action["servings"] = action.pop("quantity")
        turn["action"] = action
    if body.cart is not None:
        turn["cart"] = [{"food_id": line.food_id, "servings": line.quantity} for line in body.cart]
    return turn


def _validated_turn(body: AssistantMessageRequest) -> TurnRequest:
    """The turn, checked against the menu before anything runs (unknown dishes are 422)."""
    try:
        return TurnRequest.model_validate(_turn(body))
    except ValidationError as exc:
        details = [
            ErrorDetail(
                location=["body", *(to_camel(str(part)) if isinstance(part, str) else part
                                    for part in error["loc"])],
                message=str(error["msg"])[:200],
                type=str(error["type"])[:100],
            )
            for error in exc.errors(include_input=False, include_url=False)[:MAX_ERROR_DETAILS]
        ]  # fmt: skip
        raise ApiError(422, "validation_error", VALIDATION_ERROR_MESSAGE, details=details) from None


def _cart_context(body: AssistantMessageRequest) -> str:
    if body.cart is None:
        return ""
    lines = sorted([line.food_id, line.quantity] for line in body.cart)
    return json.dumps({"cart": lines}, separators=(",", ":"))


def _api_action(action: dict[str, Any]) -> AssistantAction:
    """An internal action (servings) as the API action the client sends back (quantity)."""
    payload = dict(action)
    if "items" in payload:
        payload["items"] = [
            {"food_id": item["food_id"], "quantity": item["servings"]} for item in payload["items"]
        ]
    if "servings" in payload:
        payload["quantity"] = payload.pop("servings")
    return _ACTION.validate_python(payload)


def _ai_status(orchestrator: Orchestrator, request: Request, limit: str | None) -> AIStatusResponse:
    if limit is not None:
        return AIStatusResponse(available=False, reason=limit)
    ai = getattr(request.app.state, "ai", None)
    if ai is None:
        return AIStatusResponse(available=False, reason="not_configured")
    states = ai.router.availability()
    if any(state == "ready" for state in states.values()):
        return AIStatusResponse(available=True, reason=None)
    reasons = sorted(set(states.values()))
    return AIStatusResponse(available=False, reason=reasons[0] if reasons else "not_configured")


def _completed(result: TurnResult, channel: str) -> dict[str, Any] | None:
    branch = result.results.get(channel)
    if branch is None or branch["status"] != "completed" or branch["data"] is None:
        return None
    return branch["data"]


def build_response(
    result: TurnResult,
    request_key: str,
    ai: AIStatusResponse,
    *,
    reviewed_revision: int | None = None,
) -> AssistantMessageResponse:
    """The API response for a turn. ``reviewed_revision`` is the draft revision an
    open order review shows (``OrderWorkflow.open_review_revision``)."""
    recommendation = None
    if (data := _completed(result, "recommendation")) and result.recommendation_id:
        found = cast(RecommendationData, data)
        recommendation = RecommendationResponse(
            recommendation_id=result.recommendation_id,
            basis="one_serving_each",
            simulated=True,
            choices=[
                ChoiceResponse(
                    choice_id=choice["id"],
                    kind=choice["kind"],  # type: ignore[arg-type]
                    lines=[
                        ChoiceLineResponse(
                            food_id=line["food_id"],
                            name=line["name"],
                            quantity=line["servings"],
                            unit_price_paise=line["unit_price_paise"],
                            subtotal_paise=line["unit_price_paise"] * line["servings"],
                        )
                        for line in choice["lines"]
                    ],
                    total_paise=choice["total_paise"],
                    estimated_minutes=choice["minutes"],
                    outcome=choice["outcome"],  # type: ignore[arg-type]
                    reasons=list(choice["reasons"]),
                )
                for choice in found["choices"]
            ],
        )
    draft = None
    if data := _completed(result, "draft"):
        found_draft = cast(DraftData, data)
        draft = DraftResponse(
            revision=found_draft["revision"],
            currency="INR",
            lines=[
                DraftLineResponse(
                    food_id=line["food_id"],
                    name=line["name"],
                    serving_unit=line["serving_unit"],
                    quantity=line["servings"],
                    unit_price_paise=line["unit_price_paise"],
                    subtotal_paise=line["subtotal_paise"],
                )
                for line in found_draft["lines"]
            ],
            total_servings=found_draft["total_servings"],
            total_paise=found_draft["total_paise"],
            special_instructions=found_draft["special_instructions"],
            reviewed=reviewed_revision is not None and reviewed_revision == found_draft["revision"],
        )
    services: list[ServiceRequestResponse] = []
    if data := _completed(result, "service"):
        services = [
            ServiceRequestResponse.model_validate(record)
            for record in cast(ServiceData, data)["records"]
        ]
    order_status = None
    if data := _completed(result, "orders"):
        found_orders = cast(OrdersData, data)
        pending = found_orders["review"]
        order_status = AssistantOrderStatusResponse(
            orders=[
                OrderStatusSummary.model_validate({**order, "simulated": True})
                for order in found_orders["orders"]
            ],
            pending_review=PendingReviewResponse.model_validate(pending) if pending else None,
            unknown_order=found_orders["unknown_order"],
            simulated=True,
        )
    return AssistantMessageResponse(
        request_key=request_key,
        turn_id=result.turn_id,
        replayed=False,
        status=result.status,
        intent=result.intent,
        intents=list(result.intents),
        route=result.route,  # type: ignore[arg-type]
        reply=AssistantReplyResponse(
            text=result.reply,
            citations=[
                CitationResponse(id=str(citation["id"]), label=str(citation["label"]))
                for citation in result.citations
            ],
        ),
        operations=result.operations,  # type: ignore[arg-type]
        recommendation=recommendation,
        draft=draft,
        service_requests=services,
        order_status=order_status,
        suggested_actions=[
            SuggestedActionResponse(label=item["label"], action=_api_action(item["action"]))
            for item in result.suggested
        ],
        execution=ExecutionResponse(
            steps=[ExecutionStepResponse.model_validate(step) for step in result.steps],
            tool_calls=sum(1 for step in result.steps if step["kind"] == "tool"),
            model_calls=sum(1 for step in result.steps if step["kind"] == "model"),
            provider_calls=result.provider_calls,
            elapsed_ms=result.elapsed_ms,
            ai=ai,
        ),
        error=result.error,
        service=ServiceClockResponse.model_validate(result.service) if result.service else None,
    )


async def _reviewed_revision(
    request: Request, token: str | None, result: TurnResult | None = None
) -> int | None:
    """The draft revision the session's open order review shows, when a draft is shown."""
    orders = getattr(request.app.state, "orders", None)
    if orders is None or (result is not None and _completed(result, "draft") is None):
        return None
    return await run_in_threadpool(orders.open_review_revision, token)


def storable(response: AssistantMessageResponse) -> dict[str, Any]:
    """The response as stored for replays: at most ``MAX_STORED_RESULT_BYTES`` of JSON.

    A response that is too large loses its execution steps first, then most of the
    reply text; the totals, choices and draft stay.
    """
    stored = response.model_dump(mode="json", by_alias=True)

    def size() -> int:
        return len(json.dumps(stored, ensure_ascii=False, separators=(",", ":")).encode())

    if size() > MAX_STORED_RESULT_BYTES:
        stored["execution"]["steps"] = []
    if size() > MAX_STORED_RESULT_BYTES:
        stored["reply"]["text"] = stored["reply"]["text"][:1500]
        stored["suggestedActions"] = []
    return stored


def _ai_error(exc: AIError) -> ApiError:
    headers = {}
    if exc.retry_after_seconds is not None:
        headers["Retry-After"] = str(exc.retry_after_seconds)
    return ApiError(exc.status_code, exc.code, exc.message, headers=headers)  # type: ignore[arg-type]


@router.post(
    "/message",
    summary="One turn with the assistant: a message or an explicit action",
    description=(
        "Messages go through usage protection; actions (buttons) never call a model. "
        "Draft changes and service requests only come from explicit requests and actions; "
        "nothing is ordered and no stock is reserved or deducted."
    ),
    responses=_ERRORS,
)
async def message(
    body: AssistantMessageRequest,
    request: Request,
    orchestrator: OrchestratorDep,
    settings: SettingsDep,
    token: SessionTokenDep,
) -> AssistantMessageResponse:
    turn = _validated_turn(body)
    with session_errors(settings):
        try:
            if body.message is None:
                result = await orchestrator.handle(token, turn, request_key=body.request_key)
                return build_response(
                    result,
                    body.request_key,
                    _ai_status(orchestrator, request, None),
                    reviewed_revision=await _reviewed_revision(request, token, result),
                )
            ai = getattr(request.app.state, "ai", None)
            if ai is None:
                raise ApiError(503, "service_unavailable", _UNAVAILABLE)
            client_ip = client_address(request, settings.trusted_proxy_hops)
            async with ai.guard.admit(
                token,
                client_ip=client_ip,
                message=body.message,
                request_key=body.request_key,
                context=_cart_context(body),
                deterministic_fallback=True,
            ) as admission:
                if admission.replayed:
                    replay = AssistantMessageResponse.model_validate(admission.result or {})
                    await orchestrator.record_replay(token, admission.result)
                    return replay.model_copy(update={"replayed": True})
                result = await orchestrator.handle(
                    token,
                    turn,
                    budget=admission.budget,
                    request_key=body.request_key,
                    ai_unavailable=admission.ai_unavailable,
                )
                response = build_response(
                    result,
                    body.request_key,
                    _ai_status(orchestrator, request, admission.ai_unavailable),
                    reviewed_revision=await _reviewed_revision(request, token, result),
                )
                admission.complete(storable(response))
            return response
        except TurnInProgress:
            raise ApiError(
                409,
                "turn_in_progress",
                "Your previous message is still being answered.",
                headers={"Retry-After": "2"},
            ) from None
        except AIError as exc:
            raise _ai_error(exc) from None


_FOOD_IDS = frozenset(item.id for item in MENU_SEED)


def _drafts(request: Request) -> DraftService:
    drafts: DraftService | None = getattr(request.app.state, "drafts", None)
    if drafts is None:
        raise ApiError(503, "service_unavailable", _UNAVAILABLE)
    return drafts


def _draft_response(view: DraftView, reviewed_revision: int | None) -> DraftResponse:
    lines = view.quote.lines if view.quote is not None else ()
    return DraftResponse(
        revision=view.revision,
        currency="INR",
        lines=[
            DraftLineResponse(
                food_id=line.food_id,
                name=line.name,
                serving_unit=line.serving_unit,
                quantity=line.servings,
                unit_price_paise=line.unit_price_paise,
                subtotal_paise=line.subtotal_paise,
            )
            for line in lines
        ],
        total_servings=view.quote.total_servings if view.quote is not None else 0,
        total_paise=view.quote.total_paise if view.quote is not None else 0,
        special_instructions=view.special_instructions,
        reviewed=reviewed_revision is not None and reviewed_revision == view.revision,
    )


def _invalid_dishes(problems: list[tuple[int, str, str]]) -> ApiError:
    return ApiError(
        422,
        "validation_error",
        VALIDATION_ERROR_MESSAGE,
        details=[
            ErrorDetail(location=["body", "items", index, "foodId"], message=message, type=kind)
            for index, kind, message in problems[:MAX_ERROR_DETAILS]
        ],
    )


@router.get(
    "/draft",
    summary="The caller's draft order, priced from the menu (never ordered by itself)",
    responses={401: _ERRORS[401]},
)
async def get_draft(
    request: Request, settings: SettingsDep, token: SessionTokenDep
) -> DraftResponse:
    drafts = _drafts(request)
    with session_errors(settings):
        view = await run_in_threadpool(drafts.get, token)
        reviewed = await _reviewed_revision(request, token)
    return _draft_response(view, reviewed)


@router.put(
    "/draft",
    summary="Make the draft the order the guest sees (dishes, servings and note)",
    description=(
        "The app sends this before a chat turn, so the assistant works on the order the "
        "guest sees. Only dish IDs, serving counts and the note are accepted; prices come "
        "from the menu. The same dishes and servings (in any order) with the same note "
        "change nothing, so an open order review stays valid; any other change gives a "
        "new revision and an open review must be repeated before confirming. Nothing is "
        "ordered, reserved or deducted."
    ),
    responses={**_ERRORS, 422: {"model": ErrorResponse, "description": "Invalid body or dishes."}},
)
async def put_draft(
    body: DraftSyncRequest, request: Request, settings: SettingsDep, token: SessionTokenDep
) -> DraftResponse:
    unknown = [
        (index, "unknown_menu_item", "Not on the menu.")
        for index, item in enumerate(body.items)
        if item.food_id not in _FOOD_IDS
    ]
    if unknown:
        raise _invalid_dishes(unknown)
    drafts = _drafts(request)
    lines = [CartRequestLine(food_id=item.food_id, servings=item.quantity) for item in body.items]
    with session_errors(settings):
        try:
            change = await run_in_threadpool(
                lambda: drafts.replace(
                    token,
                    lines,
                    special_instructions=body.special_instructions,
                    request_key=body.request_key,
                )
            )
        except DraftRejected as exc:
            index = next(
                (i for i, item in enumerate(body.items) if item.food_id == exc.food_id), None
            )
            if index is None:
                raise ApiError(422, "validation_error", exc.message) from None
            raise _invalid_dishes([(index, exc.reason, exc.message)]) from None
        reviewed = await _reviewed_revision(request, token)
    return _draft_response(change.draft, reviewed)
