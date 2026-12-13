"""Pure ASGI HTTP metrics middleware and route-template resolution."""

import asyncio
import re
import time
from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute
from starlette.routing import Mount, compile_path
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.metrics import (
    HTTP_REQUEST_DURATION_SECONDS,
    HTTP_REQUESTS_IN_FLIGHT,
    HTTP_REQUESTS_TOTAL,
    normalize_method,
    safe_record,
)

_EXACT_ROUTE_LABELS = (
    "/",
    "/privacy",
    "/delete-account",
    "/docs",
    "/openapi.json",
    "/redoc",
)
_PARAM_PATTERN = re.compile(r"\{[^}]+\}")


class RouteTemplateResolver:
    """Resolve request scopes to full, low-cardinality route templates."""

    def __init__(self, app: FastAPI) -> None:
        self._route_labels: dict[int, str] = {}
        self._exact_labels: dict[str, str] = {path: path for path in _EXACT_ROUTE_LABELS}
        matchers: list[tuple[re.Pattern[str], str]] = []
        self._walk(app.router.routes, "", matchers)
        matchers.sort(key=lambda item: self._specificity(item[1]), reverse=True)
        self._matchers = matchers

    def _walk(
        self,
        routes: list[Any],
        prefix: str,
        matchers: list[tuple[re.Pattern[str], str]],
    ) -> None:
        for route in routes:
            included_router = getattr(route, "original_router", None)
            if included_router is not None:
                include_context = getattr(route, "include_context", None)
                include_prefix = (
                    include_context.prefix
                    if include_context is not None
                    else getattr(included_router, "prefix", "")
                )
                self._walk(included_router.routes, prefix + include_prefix, matchers)
                continue

            if isinstance(route, APIRoute):
                template = prefix + route.path_format
                self._route_labels[id(route)] = template
                regex, _, _ = compile_path(prefix + route.path)
                matchers.append((regex, template))
                continue

            if isinstance(route, Mount):
                label = prefix + route.path + "/{path}"
                regex, _, _ = compile_path(prefix + route.path + "/{path:path}")
                matchers.append((regex, label))

    @staticmethod
    def _specificity(template: str) -> tuple[int, int]:
        static = _PARAM_PATTERN.sub("", template)
        return len(static), template.count("/")

    def label(self, scope: Mapping[str, Any]) -> str:
        route = scope.get("route")
        if route is not None:
            label = self._route_labels.get(id(route))
            if label is not None:
                return label

        path = scope.get("path") or "/"
        exact = self._exact_labels.get(path)
        if exact is not None:
            return exact

        for regex, label in self._matchers:
            if regex.match(path):
                return label
        return "unmatched"


class MetricsMiddleware:
    """Record HTTP request counts, durations, and in-flight requests."""

    def __init__(self, app: ASGIApp, resolver: RouteTemplateResolver) -> None:
        self.app = app
        self.resolver = resolver

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = normalize_method(scope.get("method", ""))
        status = 500
        started = time.perf_counter()
        safe_record(lambda: HTTP_REQUESTS_IN_FLIGHT.inc())

        async def send_with_status(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_with_status)
        except asyncio.CancelledError:
            raise
        except Exception:
            self._record(method, self.resolver.label(scope), 500, time.perf_counter() - started)
            raise
        else:
            self._record(method, self.resolver.label(scope), status, time.perf_counter() - started)
        finally:
            safe_record(lambda: HTTP_REQUESTS_IN_FLIGHT.dec())

    @staticmethod
    def _record(method: str, route: str, status: int, duration: float) -> None:
        safe_record(
            lambda: HTTP_REQUESTS_TOTAL.labels(
                method=method, route=route, status=str(status)
            ).inc()
        )
        safe_record(
            lambda: HTTP_REQUEST_DURATION_SECONDS.labels(
                method=method, route=route, status_class=f"{status // 100}xx"
            ).observe(duration)
        )
