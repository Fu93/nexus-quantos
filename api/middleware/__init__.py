# -*- coding: utf-8 -*-
"""
api/middleware/__init__.py
Institutional ASGI middleware package (security headers, body cap, rate limit, error sanitization).
"""
from api.middleware.security import (
    APP_VERSION,
    RequestSizeLimitMiddleware,
    SecurityHeadersMiddleware,
    TokenBucketRateLimitMiddleware,
    parse_cors_origins,
    sanitize_error_detail,
)

__all__ = [
    "APP_VERSION",
    "RequestSizeLimitMiddleware",
    "SecurityHeadersMiddleware",
    "TokenBucketRateLimitMiddleware",
    "parse_cors_origins",
    "sanitize_error_detail",
]
