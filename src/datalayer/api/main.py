import os
from fastapi import FastAPI
from datalayer.api.routes.connection import router as connection_router
from datalayer.api.routes.pipeline import router as pipeline_router
from datalayer.api.routes.query import router as query_router

from datalayer.api.watcher import DataDirectoryWatcher

app = FastAPI(
    title="datalayer API Server",
    description="Privacy-first, tiered agentic framework for data understanding.",
    version="0.0.1",
)

watcher = DataDirectoryWatcher()

# Start background watcher on startup
@app.on_event("startup")
def startup_event():
    watcher.start()

# Stop background watcher on shutdown
@app.on_event("shutdown")
def shutdown_event():
    watcher.stop()

# Include all sub-routers
app.include_router(connection_router)
app.include_router(pipeline_router)
app.include_router(query_router)
