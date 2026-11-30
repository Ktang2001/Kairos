"""Who is signed in, as the Teams and Users pages need it."""

from dataclasses import dataclass

from client.api_client import ApiClient


@dataclass
class Session:
    """A signed-in user: the client holding their token, and who they are."""

    client: ApiClient
    #: ``{"id", "name", "email", "role"}`` as the server reports it (/people/me).
    user: dict
    #: Which saved server this is (``KnownServer.id``), so settings kept per
    #: server -- like where its project files go -- stay apart. None when
    #: unknown; ``settings_key`` then falls back to the server's address.
    server_id: str | None = None

    @property
    def settings_key(self) -> str:
        """A name for this server that is safe inside a settings key."""
        raw = self.server_id or self.client.base_url
        return "".join(ch if ch.isalnum() else "_" for ch in raw)
