import json

import httpx
from dotenv import load_dotenv
from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import store
from .resilience import ProviderFailure
from .connectors import GeminiRequestError, RepositoryMismatch, configured, single_generation_attempt
from .domain import ReviewRequest
from .engine import ROOT, review, sample
from .preparation import PreparationError, PreparationService, PrepareRequest
from .persistent_review import PersistentRequest, PersistentReviewService

load_dotenv(ROOT/".env")
app = FastAPI(title="ReviewIQ", version="0.1.0", docs_url=None, redoc_url=None)
app.state.preparation = PreparationService()
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost","127.0.0.1","testserver"])


@app.middleware("http")
async def local_only(request: Request, call_next):
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.headers['host']}":
        return JSONResponse({"detail":"Cross-origin requests are disabled."}, status_code=403)
    if request.method == "POST":
        if request.headers.get("content-type","").split(";")[0] != "application/json":
            return JSONResponse({"detail":"Send JSON."}, status_code=415)
        if len(await request.body()) > 3_000_000:
            return JSONResponse({"detail":"Maximum request size is 3 MB."}, status_code=413)
    # A dashboard action authorizes one provider attempt, including on Review Latest.
    # This opt-in can only tighten the server policy. Keep it local to this request.
    token = single_generation_attempt.set(request.headers.get("X-ReviewIQ-Single-Attempt") == "1")
    try:
        response = await call_next(request)
    finally:
        single_generation_attempt.reset(token)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.exception_handler(RequestValidationError)
async def input_error(request, error):
    if request.url.path == "/api/reviews/persistent":
        return JSONResponse({"status":"failed", "code":"INVALID_REQUEST",
                             "detail":"Expected a PR number and optional strategy, top_k and use_ai."}, status_code=422)
    if request.url.path == "/api/reviews/prepare":
        return JSONResponse({"status":"failed", "code":"INVALID_REQUEST",
                             "detail":"Expected a GitHub PR number and optional strategy and top_k."}, status_code=422)
    e = error.errors()[0]
    msg = ".".join(map(str,e["loc"]))+" – "+e["msg"]
    return JSONResponse({"detail":msg}, status_code=422)


@app.get("/api/config")
def config():
    return configured()


@app.get("/api/example")
def example():
    return sample()


@app.get("/api/reviews")
def history():
    return list(store.recent())


@app.get("/api/reviews/{key}")
def previous(key: str):
    return store.lookup(key) or missing()


def missing():
    raise HTTPException(404, "Review not found.")


@app.get("/api/demo")
def preview():
    return review(ReviewRequest(), None)


@app.post("/api/reviews")
def run(req: ReviewRequest):
    return run_and_save(req)


@app.post("/api/reviews/prepare")
def prepare(req: PrepareRequest):
    try:
        return app.state.preparation.prepare(req).summary
    except PreparationError as error:
        return JSONResponse(status_code=error.status, content=error.body)


def _persistent(req, *, expected_repository_id=None):
    try:
        return PersistentReviewService(app.state.preparation).review(req, expected_repository_id=expected_repository_id)
    except PreparationError as error:
        return JSONResponse(status_code=error.status, content=error.body)


@app.post("/api/reviews/persistent")
def persistent(req: PersistentRequest):
    return _persistent(req)


@app.post("/api/reviews/{key}/latest")
def review_latest(key: str, options: object = Body(None)):
    saved = previous(key)
    if saved["source"] != "github" or not saved.get("repository_id"):
        raise HTTPException(409, "This report has no verified GitHub repository identity. Start a new import.")
    if saved["repo"].casefold() != configured()["repo"].casefold():
        raise HTTPException(409, "The configured GitHub repository differs from this saved review.")
    if saved.get("workflow") == "persistent":
        if not isinstance(options, dict) or set(options) != {"use_ai"} or options["use_ai"] is not True:
            raise HTTPException(409, "A new persistent generation requires explicit use_ai consent.")
        req = PersistentRequest(number=saved["number"], strategy=saved["retrieval"],
                                top_k=saved["top_k"], use_ai=True)
        return _persistent(req, expected_repository_id=saved["repository_id"])
    req = ReviewRequest(source="github", number=saved["number"], use_ai=saved["engine"] == "Gemini",
                        use_context=saved["retrieval"] != "Off")
    return run_and_save(req, expected_repository_id=saved["repository_id"])


def run_and_save(req, *, expected_repository_id=None):
    try:
        if req.use_ai or req.source == "github":
            with httpx.Client(timeout=45, follow_redirects=False) as client:
                report = review(req, client, expected_repository_id=expected_repository_id)
        else:
            report = review(req, None)
        store.remember(report)
        return report
    except ProviderFailure as e:
        return JSONResponse(status_code=502, content={"detail":str(e),"provider_error":e.diagnostic})
    except GeminiRequestError as e:
        raise HTTPException(502, str(e))
    except httpx.HTTPStatusError as e:
        raise HTTPException(502, f"Provider request failed with HTTP {e.response.status_code}.")
    except httpx.HTTPError:
        raise HTTPException(502, "Connection failed. Check the network and API configuration.")
    except (KeyError, IndexError, TypeError, ValidationError, json.JSONDecodeError):
        raise HTTPException(422, "Unexpected or incomplete provider data. Check the ticket, PR size and model output.")
    except RepositoryMismatch as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))
    except (OSError, ImportError, RuntimeError):
        raise HTTPException(500, "Check the local database and embedding model configuration.")


@app.get("/")
def home():
    return FileResponse(ROOT/"web/index.html")


app.mount("/assets", StaticFiles(directory=ROOT/"web"))
