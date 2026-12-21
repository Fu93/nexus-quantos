# -*- coding: utf-8 -*-
"""
api/compat.py
Python 3.14 + anyio/sniffio compatibility patches.
Ensures sync FastAPI endpoints running inside uvicorn threadpools do not crash
with NoEventLoopError on platforms with dynamic event loop detection.
"""
import asyncio

def _run_in_threadpool(func, *args, **kwargs):
    return asyncio.to_thread(func, *args, **kwargs)

try:
    import fastapi.routing as _fastapi_routing
    import starlette.concurrency as _starlette_concurrency

    _fastapi_routing.run_in_threadpool = _run_in_threadpool
    _starlette_concurrency.run_in_threadpool = _run_in_threadpool
except Exception:
    pass

try:
    import anyio._core._eventloop as _anyio_eventloop
    _orig_current_async_library = _anyio_eventloop.current_async_library

    def _robust_current_async_library():
        result = _orig_current_async_library()
        if result is None:
            import asyncio as _asyncio
            try:
                _asyncio.get_running_loop()
                return "asyncio"
            except RuntimeError:
                pass
        return result

    _anyio_eventloop.current_async_library = _robust_current_async_library
except Exception:
    pass
