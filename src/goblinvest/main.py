"""App factory. Run with:

uv run uvicorn goblinvest.main:app --reload --port 8080
"""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request, status
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from goblinvest import db
from goblinvest.auth import (
    SESSION_COOKIE,
    CsrfInvalid,
    NotAuthenticated,
    clear_session_cookie,
    csrf_guard,
)
from goblinvest.config import settings
from goblinvest.db import init_db
from goblinvest.keyring import VaultLocked
from goblinvest.routes import auth as auth_routes
from goblinvest.routes import dashboards, pages, unlock, vault_settings
from goblinvest.routes import settings as settings_routes
from goblinvest.templates import STATIC_DIR, templates

VENDOR_DIR = STATIC_DIR / "vendor"
from goblinvest.vaults import forbid_password_prompts


class Static(StaticFiles):
    """`/static`, with the vendored libraries cached for good.

    Everything under `static/vendor/` has its version in its path
    (`echarts-6.1.0/`), so a new version is a new URL and a browser never needs
    to ask about the old one again: ECharts' ~1.1MB is downloaded once per
    browser, not once per dashboard. The app's own files are versionless and
    keep the default, revalidating with their ETag.
    """

    def file_response(self, full_path, *args, **kwargs):
        response = super().file_response(full_path, *args, **kwargs)
        if VENDOR_DIR in Path(full_path).parents:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    # Importing core pulls in pandas, which costs ~330ms. Pay it at boot so the
    # first page load doesn't; without this, the first /month is 340ms and every
    # one after it is 7ms, which reads as "the app is slow" on exactly the
    # request a person is most likely to notice.
    import goblinvest_core  # noqa: F401

    # There is no terminal behind a request, so a core call that reaches for
    # one must fail loudly and immediately rather than hang. Vault passwords
    # come from `keyring` instead.
    forbid_password_prompts()

    yield


def create_app() -> FastAPI:
    # The interactive docs are handy while JSON endpoints don't exist yet, but
    # they're a map of every route for anyone who finds the server, so prod
    # turns them off. Nothing else reads these three arguments.
    hidden = {"docs_url": None, "redoc_url": None, "openapi_url": None}
    doc_urls = hidden if settings().is_prod else {}

    # csrf_guard is registered on the app, not on each router: a POST route
    # added later is protected by existing, not by remembering to opt in.
    app = FastAPI(
        title="Goblinvest",
        lifespan=lifespan,
        dependencies=[Depends(csrf_guard)],
        **doc_urls,
    )

    @app.exception_handler(NotAuthenticated)
    async def _to_login(request: Request, exc: NotAuthenticated):
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)

    @app.exception_handler(VaultLocked)
    def _logged_out(request: Request, exc: VaultLocked):
        # Logged in means unlocked (user, 2026-11-13), so a session whose
        # vault password isn't in memory -- a server restart, or a logout in
        # another browser -- is ended here, and logging in again unlocks.
        token = request.cookies.get(SESSION_COOKIE)
        if token:
            conn = db.connect()
            try:
                db.delete_session(conn, token)
                conn.commit()
            finally:
                conn.close()
        response = RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
        clear_session_cookie(response)
        return response

    @app.exception_handler(CsrfInvalid)
    async def _csrf_failed(request: Request, exc: CsrfInvalid):
        # Realistically this is a form left open across a logout, so the page
        # says what to do rather than just refusing.
        return templates.TemplateResponse(
            request, "csrf.html", {}, status_code=status.HTTP_403_FORBIDDEN
        )

    # Compressed here rather than app-wide: static files hold no secrets, so
    # none of the compression side channels that apply to a page carrying a
    # CSRF token next to reflected input. ECharts goes from 1.1MB to ~370KB.
    app.mount("/static", GZipMiddleware(Static(directory=str(STATIC_DIR))), name="static")
    app.include_router(auth_routes.router)
    app.include_router(unlock.router)
    app.include_router(settings_routes.router)
    app.include_router(vault_settings.router)
    app.include_router(dashboards.router)
    app.include_router(pages.router)
    return app


app = create_app()
