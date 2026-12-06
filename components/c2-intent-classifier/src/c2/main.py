from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse

from c2.api.classify import router as classify_router
from c2.api.health import router as health_router
from c2.config import COMPONENT_ROOT, get_settings
from c2.limits import BodySizeLimit
from c2.runtime import Runtime, get_runtime, set_runtime

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def build_runtime() -> Runtime:
    from c2.classifier.predict import ClassifierService
    from c2.embedding.encoder import EmbeddingEncoder
    from c2.events import EventSender
    from c2.log.verdicts import VerdictLog
    from c2.similarity.chroma_store import SimilarityStore

    settings = get_settings()
    encoder = EmbeddingEncoder(settings)
    return Runtime(
        classifier=ClassifierService(settings),
        similarity=SimilarityStore(settings, encoder),
        events=EventSender(settings),
        verdicts=VerdictLog(settings),
    )


def create_app(runtime: Runtime | None = None) -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        set_runtime(runtime or build_runtime())
        current = get_runtime()
        current.events.start()
        # Warm-up: the first torch/embedder call is ~10x slower; pay it before traffic arrives.
        for _ in range(2):
            current.similarity.search("warm-up request for the similarity branch")
            current.classifier.predict("warm-up request for the classifier branch")
        logging.getLogger("c2").info(
            "C2 ready: classifier=%s chroma=%s vectors=%s",
            current.classifier.status,
            current.similarity.status,
            current.similarity.vector_count,
        )
        try:
            yield
        finally:
            current.events.stop()

    app = FastAPI(
        title="MediGuard C2 Intent Classifier", version=settings.model_version, lifespan=lifespan
    )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request, exc: RequestValidationError) -> JSONResponse:
        # Error bodies never echo the prompt (CONTRACTS §3, NFR3).
        errors = [
            {"loc": list(e.get("loc", [])), "msg": e.get("msg"), "type": e.get("type")}
            for e in exc.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": errors})

    app.add_middleware(BodySizeLimit, max_bytes=settings.max_body_bytes)
    app.include_router(health_router)
    app.include_router(classify_router)

    demo_page = COMPONENT_ROOT / "demo" / "tester" / "index.html"
    if settings.dev_ui and demo_page.is_file():

        @app.get("/", include_in_schema=False)
        def demo() -> FileResponse:
            return FileResponse(demo_page)

    return app


app = create_app()


def run() -> None:
    import uvicorn

    settings = get_settings()
    uvicorn.run("c2.main:app", host=settings.host, port=settings.port, reload=False, workers=1)


if __name__ == "__main__":
    run()
