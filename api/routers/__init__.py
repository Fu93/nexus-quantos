"""
API Routers Aggregator
Nexus QuantOS Decoupled Endpoint Routers
"""

from api.routers.health import router as health_router
from api.routers.tasks import router as tasks_router
from api.routers.streams import router as streams_router
from api.routers.market import router as market_router
from api.routers.signals import router as signals_router
from api.routers.views import router as views_router
from api.routers.charts import router as charts_router
from api.routers.terminal import router as terminal_router

__all__ = [
    "health_router",
    "tasks_router",
    "streams_router",
    "market_router",
    "signals_router",
    "views_router",
    "charts_router",
    "terminal_router",
]
