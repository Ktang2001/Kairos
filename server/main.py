"""The Kairos server: builds the FastAPI app that every request goes through.

``create_app()`` assembles it from three kinds of parts:

* **start-up** (``lifespan``): makes sure the role rows exist and every team
  has its team chat;
* **protections** (middleware + error handlers from ``server/api/protection.py``)
  that run before any route: request-size limit, local-only API docs, a
  clean 422 for absurdly large numbers;
* **routers**, one per area: health, auth (sign-in/accounts), messages,
  teams, projects (with the Gantt chart), tasks, dashboard, users (admin), people, conversations, chat messages, attachments,
  meetings, server settings, and the live-chat websocket.

Run it with ``python -m server.main`` or through the server window
(``python -m server.gui``).

MERGE NOTE: when another branch brings new routers, *add* their
``include_router`` lines to ``create_app`` below. Do not take another branch's
older copy of this file: it would silently drop the protections and the role
set-up (search this file for MERGE-CRITICAL).
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.exc import OperationalError

from server import log_redaction
from server.api.attachments import router as attachments_router
from server.api.auth import router as auth_router
from server.api.chat_messages import router as chat_messages_router
from server.api.conflicts import router as conflicts_router
from server.api.conversations import router as conversations_router
from server.api.dashboard import router as dashboard_router
from server.api.health import router as health_router
from server.api.meetings import router as meetings_router
from server.api.messages import router as messages_router
from server.api.people import router as people_router
from server.api.project_files import router as project_files_router
from server.api.projects import router as projects_router
from server.api.protection import (
    BodySizeLimitMiddleware,
    LocalOnlyDocsMiddleware,
    number_too_large,
)
from server.api.server_settings import router as server_settings_router
from server.api.tasks import router as tasks_router
from server.api.teams import router as teams_router
from server.api.users import router as users_router
from server.api.ws_chat import router as ws_chat_router
from server.db.schema_check import database_problem
from server.db.session import get_db
from server.services import auth_service, team_service


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Make sure the role rows exist before the first request is served.

    A database built by ``alembic upgrade head`` has a ``roles`` table but no
    rows in it, and without them every registration fails with a 500.

    The session comes from ``get_db`` -- honouring any dependency override --
    so the test suite's throwaway database is the one that gets seeded, not
    the development file.
    """
    # MERGE-CRITICAL: keep this start-up step. If lost: on a freshly migrated
    # database every registration fails with a 500 (no roles to assign).
    # Guarded by: tests/server/test_startup.py.
    get_session = app.dependency_overrides.get(get_db, get_db)
    session_gen = get_session()
    db = next(session_gen)
    try:
        # A database that was never upgraded would start fine and then answer
        # 500 on the pages that use the newer tables: refuse to start instead.
        if problem := database_problem(db.connection()):
            raise RuntimeError(problem)
        auth_service.ensure_roles(db)
        team_service.ensure_team_conversations(db)
    except OperationalError as exc:
        raise RuntimeError(
            "The database has not been set up. From the repo root, run:\n"
            "    alembic -c server/db/alembic.ini upgrade head"
        ) from exc
    finally:
        session_gen.close()
    yield


def create_app() -> FastAPI:
    """Build the FastAPI app: protections and every router. Tests call this for a
    fresh app with clean state.
    """
    app = FastAPI(title="Kairos API", lifespan=lifespan)

    # Keep login tokens (the chat WebSocket's ?token=) out of uvicorn's logs.
    log_redaction.install()

    # MERGE-CRITICAL: keep these three lines. If lost: one huge request can
    # exhaust the host's memory, the API map is shown to anyone on the network,
    # and oversized ids crash requests with a 500. (The sign-in lockout lives
    # in auth_service since the merge.) Guarded by: tests/server/test_security.py.
    #
    # Middleware added last runs first: docs check, then the body-size limit.
    app.add_middleware(BodySizeLimitMiddleware)
    app.add_middleware(LocalOnlyDocsMiddleware)
    app.add_exception_handler(OverflowError, number_too_large)

    # One router per area of the API. New areas: add a line, keep the others.
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(messages_router)
    app.include_router(teams_router)
    app.include_router(projects_router)
    app.include_router(tasks_router)
    app.include_router(project_files_router)
    app.include_router(conflicts_router)
    app.include_router(dashboard_router)
    app.include_router(users_router)
    app.include_router(people_router)
    app.include_router(conversations_router)
    app.include_router(chat_messages_router)
    app.include_router(attachments_router)
    app.include_router(meetings_router)
    app.include_router(server_settings_router)
    app.include_router(ws_chat_router)
    return app


app = create_app()

#: Where ``kairos-server-headless`` listens by default: the same as the server
#: window (server/gui.py HOST and PORT; tests/server/test_launch.py checks).
#: Not imported from there, so a machine without a display never loads Qt.
HEADLESS_HOST = "0.0.0.0"
HEADLESS_PORT = 8000


def serve(argv: list[str] | None = None) -> None:
    """Run the server without a window (``kairos-server-headless``): for a Linux
    or Windows machine with no display, or a terminal session. Ctrl+C stops it.

    The same as the server window apart from the window: HTTPS with the same
    self-signed certificate (made on first start, server/tls.py), whose
    fingerprint is printed for teammates to compare, and the same refusal of a
    database that needs ``kairos-upgrade-db``. The server window
    (``kairos-server``, server/gui.py) also finds a free port and shows the
    address to give teammates.
    """
    import argparse

    import uvicorn

    from server.db.config import TLS_DIR
    from server.db.schema_check import database_problem
    from server.db.session import SessionLocal
    from server.tls import ensure_server_cert, fingerprint_sha256

    parser = argparse.ArgumentParser(
        prog="kairos-server-headless", description="Run the Kairos server without a window."
    )
    parser.add_argument(
        "--host", default=HEADLESS_HOST, help=f"address to listen on (default {HEADLESS_HOST})"
    )
    parser.add_argument(
        "--port", type=int, default=HEADLESS_PORT, help=f"port (default {HEADLESS_PORT})"
    )
    args = parser.parse_args(argv)

    if problem := database_problem(SessionLocal.kw["bind"]):
        raise SystemExit(problem)
    # The same files as the server window (server/gui.py CERT_PATH, KEY_PATH), so
    # clients that pinned this server's certificate there still trust it here.
    cert_path, key_path = TLS_DIR / "cert.pem", TLS_DIR / "key.pem"
    ensure_server_cert(cert_path, key_path)
    print(f"Kairos server on https://{args.host}:{args.port}")
    print(f"Certificate fingerprint (SHA-256): {fingerprint_sha256(cert_path)}")
    # MERGE-CRITICAL: proxy_headers=False, as below and in server/gui.py.
    # MERGE-CRITICAL: always HTTPS - passwords and sign-in tokens cross the network.
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        proxy_headers=False,
        ssl_certfile=str(cert_path),
        ssl_keyfile=str(key_path),
    )


if __name__ == "__main__":
    import uvicorn

    # MERGE-CRITICAL: keep proxy_headers=False (here and in server/gui.py).
    # No proxy sits in front of Kairos, so X-Forwarded-For must not be
    # trusted: it would let a caller fake their address in the logs.
    # Guarded by: tests/server/test_gui.py.
    uvicorn.run("server.main:app", host="0.0.0.0", port=8000, reload=True, proxy_headers=False)
