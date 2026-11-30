import logging

from sqlalchemy.orm import Session

from server.db.config import resolve_upload_root
from server.models.server_settings import ServerSettings

logger = logging.getLogger(__name__)


def get_settings(db: Session) -> ServerSettings:
    settings = db.get(ServerSettings, 1)
    if settings is None:
        raise RuntimeError("server_settings row is missing - it should be seeded by migration")
    return settings


def update_settings(
    db: Session,
    display_name: str | None = None,
    upload_root: str | None = None,
    max_upload_size_bytes: int | None = None,
) -> ServerSettings:
    """Update any subset of the server's settings.

    Validates `upload_root` is an actually-writable directory before persisting it.
    The host's own Server GUI (in-process) and a remote global-admin's PUT /server/info
    both funnel through this one function, so there is exactly one place that
    normalizes/validates these values (see server/gui.py and server/api/server_settings.py).
    """
    settings = get_settings(db)

    if upload_root is not None:
        resolved = resolve_upload_root(upload_root)
        try:
            resolved.mkdir(parents=True, exist_ok=True)
            probe = resolved / ".kairos_write_check"
            probe.touch()
            probe.unlink()
        except OSError as exc:
            # The OS error quotes paths on the host; this message can reach a
            # remote admin's client, so the details go to the server log only.
            logger.error("Upload folder %s is not usable: %s", resolved, exc)
            raise ValueError(
                "That upload folder can't be used: it doesn't exist and can't be created, "
                "or the server isn't allowed to write to it."
            ) from exc
        settings.upload_root = str(resolved)

    if display_name is not None:
        display_name = display_name.strip()
        if not display_name:
            raise ValueError("display_name cannot be empty")
        settings.display_name = display_name

    if max_upload_size_bytes is not None:
        if max_upload_size_bytes <= 0:
            raise ValueError("max_upload_size_bytes must be positive")
        settings.max_upload_size_bytes = max_upload_size_bytes

    db.commit()
    db.refresh(settings)
    return settings
