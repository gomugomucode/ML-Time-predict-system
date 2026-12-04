from __future__ import annotations

import datetime
from typing import Any

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.utils import timezone
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from api.ml_service import WaitTimePredictor, predict_waiting_time
from api.models import Counter, PredictionLog, Service, Ticket


class ApiRootView(APIView):
    """
    GET / and GET /api/
    Root API directory providing links to active services, endpoints, and docs.
    """

    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        predictor = WaitTimePredictor.get_instance()
        return Response(
            {
                "service": "ML Queue Waiting-Time Prediction & Management System",
                "version": "1.0.0",
                "status": "online",
                "ml_engine_ready": predictor.is_ready(),
                "endpoints": {
                    "issue_ticket": request.build_absolute_uri("/api/tickets/issue/"),
                    "call_next_ticket": request.build_absolute_uri(
                        "/api/counters/1/call-next/"
                    ),
                    "complete_counter_ticket": request.build_absolute_uri(
                        "/api/counters/1/complete/"
                    ),
                    "queue_status": request.build_absolute_uri("/api/queue/status/"),
                    "predict_wait_time": request.build_absolute_uri("/api/predict/"),
                    "admin_dashboard": request.build_absolute_uri("/admin/"),
                },
                "quick_test_instructions": {
                    "issue_ticket": {
                        "method": "POST",
                        "url": request.build_absolute_uri("/api/tickets/issue/"),
                        "sample_body": {"service_code": "ACC"},
                    },
                    "call_next": {
                        "method": "POST",
                        "url": request.build_absolute_uri("/api/counters/1/call-next/"),
                    },
                    "predict_wait_time": {
                        "method": "POST",
                        "url": request.build_absolute_uri("/api/predict/"),
                        "sample_body": {
                            "queue_length": 8,
                            "hour_of_day": 14,
                            "active_counters": 2,
                        },
                    },
                },
            },
            status=status.HTTP_200_OK,
        )


class PredictWaitTimeView(APIView):
    """
    POST /api/predict/
    Real-time waiting-time prediction endpoint powered by RandomForest ML model
    with sub-millisecond Average Service Time (AST) analytical fallback.
    """

    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        predictor = WaitTimePredictor.get_instance()
        is_ready = predictor.is_ready()
        return Response(
            {
                "endpoint": "POST /api/predict/",
                "service": "Queue Wait Time Prediction API",
                "status": "ready" if is_ready else "fallback_mode",
                "active_engine": (
                    "RandomForestRegressor"
                    if is_ready
                    else "AverageServiceTimeFallback"
                ),
                "model_loaded": is_ready,
                "model_path": (
                    str(predictor.model_path) if predictor.model_path else None
                ),
                "required_parameters": {
                    "queue_length": "Non-negative integer (e.g. 8)"
                },
                "optional_parameters": {
                    "hour_of_day": "Integer 0-23 (defaults to current system hour)",
                    "day_of_week": "Integer 0-6 (0=Monday, 6=Sunday; defaults to today)",
                    "is_weekend": "0 or 1 (automatically derived if omitted)",
                    "active_counters": "Integer >= 1 (defaults to 1)",
                },
                "sample_request_payload": {
                    "queue_length": 8,
                    "hour_of_day": 14,
                    "day_of_week": 1,
                    "is_weekend": 0,
                    "active_counters": 2,
                },
            },
            status=status.HTTP_200_OK,
        )

    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        data = request.data

        if "queue_length" not in data:
            return Response(
                {"error": "Missing required field 'queue_length'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            queue_length = int(data["queue_length"])
            if queue_length < 0:
                raise ValueError
        except (TypeError, ValueError):
            return Response(
                {"error": "Field 'queue_length' must be a non-negative integer."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        now = datetime.datetime.now()

        try:
            hour_of_day = int(data.get("hour_of_day", now.hour))
            if not 0 <= hour_of_day <= 23:
                raise ValueError
        except (TypeError, ValueError):
            return Response(
                {"error": "Field 'hour_of_day' must be an integer between 0 and 23."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            day_of_week = int(data.get("day_of_week", now.weekday()))
            if not 0 <= day_of_week <= 6:
                raise ValueError
        except (TypeError, ValueError):
            return Response(
                {
                    "error": "Field 'day_of_week' must be an integer between 0 and 6 (0=Monday, 6=Sunday)."
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            is_weekend = int(data.get("is_weekend", 1 if day_of_week >= 5 else 0))
            if is_weekend not in (0, 1):
                raise ValueError
        except (TypeError, ValueError):
            return Response(
                {"error": "Field 'is_weekend' must be 0 or 1."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            active_counters = int(data.get("active_counters", 1))
            if active_counters < 1:
                raise ValueError
        except (TypeError, ValueError):
            return Response(
                {"error": "Field 'active_counters' must be a positive integer (>= 1)."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        predictor = WaitTimePredictor.get_instance()
        result = predictor.predict_detailed(
            queue_length=queue_length,
            hour_of_day=hour_of_day,
            day_of_week=day_of_week,
            is_weekend=is_weekend,
            active_counters=active_counters,
        )

        return Response(
            {
                "status": "success",
                "predicted_wait_minutes": result["predicted_wait_time_minutes"],
                "engine": result["engine"],
                "prediction_status": result["status"],
                "active_counters": result["active_counters"],
                "features": result["features_used"],
                "inference_latency_ms": result["latency_ms"],
            },
            status=status.HTTP_200_OK,
        )


class IssueTicketView(APIView):
    """
    POST /api/tickets/issue/
    Issues a new ticket token at the kiosk, counts the current queue ahead,
    predicts estimated wait time using the in-memory ML model, saves the ticket
    and creates a 1-to-1 PredictionLog audit snapshot for drift detection.
    """

    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        service_code = request.data.get("service_code", "ACC").upper().strip()

        # 1. Real-time service category
        service, _ = Service.objects.get_or_create(
            code=service_code, defaults={"name": f"{service_code} Service"}
        )

        # 2. Real-time queue count ahead
        current_waiting = Ticket.objects.filter(
            service=service, status="waiting"
        ).count()

        # 3. Extract arrival time features
        now = datetime.datetime.now()
        hour = now.hour
        day = now.weekday()
        weekend = 1 if day >= 5 else 0

        # Model inference via singleton
        predictor = WaitTimePredictor.get_instance()
        pred_res = predictor.predict_detailed(
            queue_length=current_waiting,
            hour_of_day=hour,
            day_of_week=day,
            is_weekend=weekend,
            active_counters=max(1, Counter.objects.filter(is_open=True).count()),
        )
        predicted_wait = pred_res["predicted_wait_time_minutes"]
        engine_used = pred_res["engine"]
        latency_ms = pred_res["latency_ms"]

        # 4. Generate unique monotonic Ticket Token (e.g. ACC-001, ACC-002, ...)
        last_ticket = Ticket.objects.filter(service=service).order_by("-id").first()
        if last_ticket and "-" in last_ticket.ticket_number:
            try:
                last_num = int(last_ticket.ticket_number.split("-")[-1])
                next_num = last_num + 1
            except ValueError:
                next_num = Ticket.objects.filter(service=service).count() + 1
        else:
            next_num = Ticket.objects.filter(service=service).count() + 1

        ticket_number = f"{service.code}-{next_num:03d}"
        while Ticket.objects.filter(ticket_number=ticket_number).exists():
            next_num += 1
            ticket_number = f"{service.code}-{next_num:03d}"

        # 5. Save ticket
        ticket = Ticket.objects.create(
            ticket_number=ticket_number,
            service=service,
            queue_length_at_arrival=current_waiting,
            predicted_wait_minutes=round(predicted_wait, 2),
            prediction_engine=engine_used,
            status="waiting",
        )

        # 6. Create audit log snapshot for drift detection
        PredictionLog.objects.create(
            ticket=ticket,
            model_version="rf_v1.0",
            queue_length=current_waiting,
            hour_of_day=hour,
            day_of_week=day,
            is_weekend=weekend,
            predicted_wait_minutes=round(predicted_wait, 2),
            engine_used=engine_used,
            inference_latency_ms=latency_ms,
        )

        # Broadcast live queue state to all connected WebSocket clients
        broadcast_queue_state()

        return Response(
            {
                "status": "success",
                "ticket_number": ticket.ticket_number,
                "people_ahead": current_waiting,
                "estimated_wait_minutes": ticket.predicted_wait_minutes,
                "created_at": ticket.created_at.strftime("%Y-%m-%d %H:%M:%S"),
            },
            status=status.HTTP_201_CREATED,
        )


def _complete_active_counter_tickets(counter: Counter) -> list[str]:
    """
    Marks any ticket currently in_service at the given counter as completed.
    Returns the list of completed ticket numbers.
    """
    active_tickets = Ticket.objects.filter(counter=counter, status="in_service")
    completed_numbers: list[str] = []
    for active_ticket in active_tickets:
        active_ticket.mark_as_completed()
        completed_numbers.append(active_ticket.ticket_number)
    return completed_numbers


class CallNextTicketView(APIView):
    """
    POST /api/counters/<counter_id>/call-next/ or /api/tickets/call/<counter_id>/
    Completes any ticket currently in service at this counter, calls the oldest
    waiting ticket in FIFO order, computes actual wait time (W_q = t_S - t_A),
    and updates the prediction audit log.
    """

    def post(
        self, request: Request, counter_id: int, *args: Any, **kwargs: Any
    ) -> Response:
        counter, _ = Counter.objects.get_or_create(counter_number=int(counter_id))

        # Get oldest ticket in FIFO order
        next_ticket = (
            Ticket.objects.filter(status="waiting").order_by("created_at").first()
        )

        if not next_ticket:
            return Response(
                {
                    "status": "empty",
                    "message": "No tickets currently waiting in line.",
                    "counter": counter.counter_number,
                },
                status=status.HTTP_200_OK,
            )

        # Auto-complete any ticket still active at this counter before calling the next one
        completed_previous = _complete_active_counter_tickets(counter)

        # Mark as called and compute actual wait time (W_q = t_S - t_A)
        # Note: mark_as_called also calls record_ground_truth on prediction_log.
        next_ticket.mark_as_called(counter)

        prediction_error = (
            round(
                abs(
                    next_ticket.actual_wait_minutes - next_ticket.predicted_wait_minutes
                ),
                2,
            )
            if next_ticket.actual_wait_minutes is not None
            else None
        )

        # Broadcast live queue state to all connected WebSocket clients
        broadcast_queue_state()

        return Response(
            {
                "status": "success",
                "called_ticket": next_ticket.ticket_number,
                "counter": counter.counter_number,
                "completed_previous_tickets": completed_previous,
                "actual_wait_minutes": next_ticket.actual_wait_minutes,
                "predicted_wait_minutes": next_ticket.predicted_wait_minutes,
                "prediction_error_minutes": prediction_error,
            },
            status=status.HTTP_200_OK,
        )


class CompleteCounterTicketView(APIView):
    """
    POST /api/counters/<counter_id>/complete/ or /api/tickets/complete/<counter_id>/
    Marks any ticket currently in_service at the counter as completed and broadcasts
    the updated queue state so the Public Display Board clears finished calls.
    """

    def post(
        self, request: Request, counter_id: int, *args: Any, **kwargs: Any
    ) -> Response:
        counter, _ = Counter.objects.get_or_create(counter_number=int(counter_id))
        completed_tickets = _complete_active_counter_tickets(counter)

        if not completed_tickets:
            return Response(
                {
                    "status": "empty",
                    "message": f"Counter {counter.counter_number} has no active ticket in service.",
                    "counter": counter.counter_number,
                },
                status=status.HTTP_200_OK,
            )

        broadcast_queue_state()

        return Response(
            {
                "status": "success",
                "completed_tickets": completed_tickets,
                "counter": counter.counter_number,
            },
            status=status.HTTP_200_OK,
        )


def get_queue_state_data() -> dict[str, Any]:
    """
    Assembles a complete snapshot of current queue state across waiting,
    in-service, and resolved tickets for WebSockets and REST polling fallback.
    """
    waiting_tickets = Ticket.objects.filter(status="waiting").order_by("created_at")
    serving_tickets = (
        Ticket.objects.filter(status="in_service")
        .select_related("counter")
        .order_by("-called_at")
    )
    recent_resolved = (
        PredictionLog.objects.filter(resolved_at__isnull=False)
        .select_related("ticket")
        .order_by("-resolved_at")[:5]
    )

    # Public Display formats:
    now_serving = [
        {
            "ticket_number": t.ticket_number,
            "counter_number": t.counter.counter_number if t.counter else 1,
            "called_at": t.called_at.strftime("%H:%M:%S") if t.called_at else "",
        }
        for t in serving_tickets[:4]
    ]
    upcoming = [
        {
            "ticket_number": t.ticket_number,
            "service_code": t.service.code,
            "estimated_wait_minutes": t.predicted_wait_minutes,
            "created_at": t.created_at.strftime("%H:%M") if t.created_at else "",
        }
        for t in waiting_tickets[:6]
    ]

    # Teller & Dashboard formats:
    waiting_list = [
        {
            "ticket_number": t.ticket_number,
            "service_code": t.service.code,
            "predicted_wait_minutes": t.predicted_wait_minutes,
            "created_at": t.created_at.strftime("%H:%M:%S"),
        }
        for t in waiting_tickets[:10]
    ]
    currently_serving = [
        {
            "ticket_number": t.ticket_number,
            "counter": t.counter.counter_number if t.counter else None,
            "called_at": (
                t.called_at.strftime("%H:%M:%S") if t.called_at else None
            ),
        }
        for t in serving_tickets[:5]
    ]
    recent_accuracy = [
        {
            "ticket_number": log.ticket.ticket_number,
            "predicted": log.predicted_wait_minutes,
            "actual": log.actual_wait_minutes,
            "error": log.absolute_error,
            "resolved_at": (
                log.resolved_at.strftime("%H:%M:%S")
                if log.resolved_at
                else None
            ),
        }
        for log in recent_resolved
    ]

    return {
        "type": "QUEUE_STATE_CHANGED",
        # Public Waiting Board keys:
        "now_serving": now_serving,
        "upcoming": upcoming,
        "total_waiting": waiting_tickets.count(),
        # Console & Dashboard keys:
        "waiting_count": waiting_tickets.count(),
        "serving_count": serving_tickets.count(),
        "open_counters": Counter.objects.filter(is_open=True).count(),
        "waiting_list": waiting_list,
        "currently_serving": currently_serving,
        "recent_accuracy": recent_accuracy,
    }


def broadcast_queue_state() -> None:
    """
    Broadcasts the updated queue state to the Django Channels 'queue_updates' group.
    Fails silently so WebSocket network issues do not interrupt HTTP transactions.
    """
    try:
        channel_layer = get_channel_layer()
        if channel_layer:
            payload = get_queue_state_data()
            async_to_sync(channel_layer.group_send)(
                "queue_updates",
                {
                    "type": "queue_event",
                    "payload": payload,
                },
            )
    except Exception as e:
        # Non-blocking log
        print(f"[WebSocket Broadcast Error] {e}")


class QueueStatusView(APIView):
    """
    GET /api/queue/status/
    Returns real-time queue overview for Public Display Board, Teller Console, and Kiosk.
    """

    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        return Response(get_queue_state_data(), status=status.HTTP_200_OK)
