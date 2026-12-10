import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from .repository import initialize_agent_log
from .jobs import initialize_jobs, run_worker
from .routes import router


@asynccontextmanager
async def lifespan(app):
    initialize_agent_log()
    initialize_jobs()
    stop = Event()
    worker = asyncio.create_task(asyncio.to_thread(run_worker, stop))
    try:
        yield
    finally:
        stop.set()
        await worker


app = FastAPI(
    title="Yenişəhər Xidmətləri Mərkəzi", docs_url=None, redoc_url=None,
    openapi_url=None, lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=Path(__file__).with_name("static")), name="static")
app.include_router(router)


@app.get("/")
def home():
    return RedirectResponse("/muraciet", status_code=303)
