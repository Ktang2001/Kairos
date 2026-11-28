"""Every request the desktop client makes to the Kairos server.

One ``ApiClient`` per server connection: it holds the server address, the
pinned TLS certificate (see client/net/cert_pinning.py) and, once signed in,
the session token. Two styles of method live here, one from each branch:

* Kaleb's (chat, people, conversations, attachments, server settings) call
  ``self._http`` directly and raise ``httpx`` errors, which those screens catch.
* Nick2's (teams, users, ``me``, projects, tasks, Gantt, dashboard, meetings) go
  through ``_request``, which turns every failure into an ``ApiError`` with a
  message fit to show -- the form the Teams, Users, Projects and Dashboard
  pages expect. The project files and conflicts methods (2026-11-28) work the
  same way, through ``_download_to`` and ``_upload_file`` for files.

Both send the same ``Authorization: Bearer <token>`` header over the same
pinned connection.
"""

import mimetypes
import os
from collections.abc import Callable
from datetime import date
from pathlib import Path

import httpx

from client.net.cert_pinning import build_pinned_ssl_context

DEFAULT_BASE_URL = "http://localhost:8000"

#: Moving a project's files can take a while: minutes to send, 10 s to connect.
FILE_TRANSFER_TIMEOUT = httpx.Timeout(300.0, connect=10.0)


class ApiError(Exception):
    """Any failed call, carrying a message fit to show the user as-is.

    ``status_code`` is the HTTP status when the server answered, or ``None``
    when it could not be reached at all.
    """

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _unreachable_message(base_url: str) -> str:
    """The message for a host that refused or never answered the connection."""
    return f"Can't reach the server at {base_url}. Is it running, and is the address right?"


def _timeout_message(base_url: str) -> str:
    """The message for a host that connected but took longer than the timeout to reply."""
    return f"The server at {base_url} took too long to answer."


def is_connection_error(message: str) -> bool:
    """True for the two messages that mean "the host didn't answer at all".

    Screens with the app-wide offline banner use this to avoid repeating the
    same problem in their own error line. Kept next to the two functions that
    build those messages so the wording can't drift apart.
    """
    return message.startswith("Can't reach the server at ") or (
        message.startswith("The server at ") and message.endswith(" took too long to answer.")
    )


def _error_message(response: httpx.Response) -> str:
    """Pull a human-readable message out of an error response.

    The server answers either ``{"detail": "..."}`` or, for a body that failed
    validation, ``{"detail": [{"loc": [..., "password"], "msg": "..."}]}``.
    """
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None

    if isinstance(detail, str):
        return detail
    if isinstance(detail, list) and detail and isinstance(detail[0], dict):
        first = detail[0]
        loc = first.get("loc") or ["", ""]
        field = str(loc[-1]).replace("_", " ").capitalize()
        message = str(first.get("msg", "is invalid"))
        message = message.removeprefix("Value error, ")
        return f"{field}: {message}" if field else message
    return f"The server returned an error ({response.status_code})."


class ApiClient:
    """Thin wrapper around the Kairos REST backend.

    Host address is configurable via the KAIROS_SERVER_URL env var (or
    the constructor arg) rather than hardcoded, since either teammate's
    machine may be hosting the backend for a given session.
    """

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        user_id: int | None = None,
        cert_pem: str | None = None,
    ) -> None:
        self.base_url = base_url or os.environ.get("KAIROS_SERVER_URL", DEFAULT_BASE_URL)
        self.token = token
        # Not used for auth (the token is the credential) - kept purely so client-side
        # views can tell "is this me" apart from other people (see
        # conversation_list_viewmodel.py, chat_viewmodel.py, manage_members_dialog.py).
        self.user_id = user_id
        # The pinned certificate for this server (see client/net/cert_pinning.py and
        # server/tls.py) - None only for http:// (tests, legacy local dev). A single
        # reused httpx.Client (rather than the bare module-level functions this used
        # to call) is what lets every request share one verified TLS connection pool.
        self.cert_pem = cert_pem
        verify = build_pinned_ssl_context(cert_pem) if cert_pem else True
        #: Called (on whatever thread made the request) the first time a signed-in
        #: request is refused with 401: the server no longer accepts the token
        #: (signed out elsewhere, expired, or every session ended by an update).
        #: The app window sets this to send the user back to sign in.
        self.on_session_expired: Callable[[], None] | None = None
        self._http = httpx.Client(
            verify=verify, timeout=5, event_hooks={"response": [self._watch_for_expiry]}
        )

    def _watch_for_expiry(self, response: httpx.Response) -> None:
        """Report a 401 on a signed-in request (not sign-in itself, whose 401
        just means a wrong password) to ``on_session_expired``."""
        callback = self.on_session_expired
        if (
            response.status_code == 401
            and callback is not None
            and self.token is not None
            and not response.request.url.path.startswith("/auth/")
        ):
            callback()

    def _auth_headers(self) -> dict[str, str]:
        """`token` (from signup/login - see client/views/auth_dialog.py) must be set
        before calling any endpoint that needs one. See server/api/dependencies.py.
        """
        if self.token is None:
            raise RuntimeError("ApiClient.token must be set before calling this endpoint")
        return {"Authorization": f"Bearer {self.token}"}

    def logout(self) -> None:
        self._http.post(f"{self.base_url}/auth/logout", headers=self._auth_headers())
        self.token = None

    def health(self) -> dict:
        response = self._http.get(f"{self.base_url}/health")
        response.raise_for_status()
        return response.json()

    def send_message(self, sender: str, content: str) -> dict:
        # The server records the signed-in user as the sender; ``sender`` is ignored.
        response = self._http.post(
            f"{self.base_url}/messages",
            json={"sender": sender, "content": content},
            headers=self._auth_headers(),
        )
        response.raise_for_status()
        return response.json()

    def get_server_info(self) -> dict:
        """The server's self-reported display name (see GET /server/info) - public,
        no auth required."""
        response = self._http.get(f"{self.base_url}/server/info")
        response.raise_for_status()
        return response.json()

    def update_server_info(
        self,
        display_name: str | None = None,
        upload_root: str | None = None,
        max_upload_size_bytes: int | None = None,
        jitsi_base_url: str | None = None,
    ) -> dict:
        """Requires the caller to hold the global admin role server-side (see
        server/api/dependencies.py::require_global_admin) - a non-admin gets a 403.
        Any field left as None is left unchanged.
        """
        response = self._http.put(
            f"{self.base_url}/server/info",
            json={
                "display_name": display_name,
                "upload_root": upload_root,
                "max_upload_size_bytes": max_upload_size_bytes,
                "jitsi_base_url": jitsi_base_url,
            },
            headers=self._auth_headers(),
        )
        response.raise_for_status()
        return response.json()

    def search_people(self, query: str, limit: int = 20) -> list[dict]:
        """Public, no auth required - see server/api/people.py."""
        response = self._http.get(
            f"{self.base_url}/people/search", params={"q": query, "limit": limit}
        )
        response.raise_for_status()
        return response.json()

    def get_person(self, user_id: int) -> dict:
        """Public, no auth required - see server/api/people.py."""
        response = self._http.get(f"{self.base_url}/people/{user_id}")
        response.raise_for_status()
        return response.json()

    def get_my_profile(self) -> dict:
        """The caller's own profile, role included - used to decide whether to show
        admin-only UI (e.g. the Server Settings page). See GET /people/me."""
        response = self._http.get(f"{self.base_url}/people/me", headers=self._auth_headers())
        response.raise_for_status()
        return response.json()

    def list_conversations(self) -> list[dict]:
        response = self._http.get(f"{self.base_url}/conversations", headers=self._auth_headers())
        response.raise_for_status()
        return response.json()

    def get_conversation(self, conversation_id: int) -> dict:
        response = self._http.get(
            f"{self.base_url}/conversations/{conversation_id}",
            headers=self._auth_headers(),
        )
        response.raise_for_status()
        return response.json()

    def add_participant(self, conversation_id: int, user_id: int, role: str = "member") -> dict:
        response = self._http.post(
            f"{self.base_url}/conversations/{conversation_id}/participants",
            json={"user_id": user_id, "role": role},
            headers=self._auth_headers(),
        )
        response.raise_for_status()
        return response.json()

    def remove_participant(self, conversation_id: int, user_id: int) -> dict:
        response = self._http.delete(
            f"{self.base_url}/conversations/{conversation_id}/participants/{user_id}",
            headers=self._auth_headers(),
        )
        response.raise_for_status()
        return response.json()

    def update_participant_role(self, conversation_id: int, user_id: int, role: str) -> dict:
        response = self._http.put(
            f"{self.base_url}/conversations/{conversation_id}/participants/{user_id}/role",
            json={"role": role},
            headers=self._auth_headers(),
        )
        response.raise_for_status()
        return response.json()

    def start_direct_conversation(self, other_user_id: int) -> dict:
        """Reuses an existing 1:1 thread with this person if one already exists."""
        response = self._http.post(
            f"{self.base_url}/conversations/direct",
            json={"other_user_id": other_user_id},
            headers=self._auth_headers(),
        )
        response.raise_for_status()
        return response.json()

    def create_group_conversation(self, name: str, member_user_ids: list[int]) -> dict:
        """The caller is auto-added as the group's admin - see
        server/services/conversation_service.py::create_group_conversation."""
        response = self._http.post(
            f"{self.base_url}/conversations/group",
            json={"name": name, "member_user_ids": member_user_ids},
            headers=self._auth_headers(),
        )
        response.raise_for_status()
        return response.json()

    def list_messages(self, conversation_id: int, after_id: int = 0, limit: int = 50) -> list[dict]:
        """The cursor sync endpoint - `after_id` defaults to 0 for full history."""
        response = self._http.get(
            f"{self.base_url}/conversations/{conversation_id}/messages",
            params={"after_id": after_id, "limit": limit},
            headers=self._auth_headers(),
        )
        response.raise_for_status()
        return response.json()

    def send_chat_message(
        self, conversation_id: int, body: str, client_token: str | None = None
    ) -> dict:
        response = self._http.post(
            f"{self.base_url}/conversations/{conversation_id}/messages",
            json={"body": body, "client_token": client_token},
            headers=self._auth_headers(),
        )
        response.raise_for_status()
        return response.json()

    def upload_attachment(
        self,
        conversation_id: int,
        file_path: str,
        caption: str | None = None,
        client_token: str | None = None,
    ) -> dict:
        """No type restriction - video/audio/documents/anything, per spec. The
        server enforces the actual size cap (see server/services/attachment_service.py);
        this is just a chunked multipart upload of whatever file was picked.
        """
        path = Path(file_path)
        content_type, _ = mimetypes.guess_type(path.name)
        data = {}
        if caption:
            data["caption"] = caption
        if client_token:
            data["client_token"] = client_token

        with path.open("rb") as file_obj:
            response = self._http.post(
                f"{self.base_url}/conversations/{conversation_id}/attachments",
                files={"file": (path.name, file_obj, content_type or "application/octet-stream")},
                data=data,
                headers=self._auth_headers(),
                timeout=30,
            )
        response.raise_for_status()
        return response.json()

    def download_attachment(self, attachment_id: int, save_path: str) -> None:
        with self._http.stream(
            "GET",
            f"{self.base_url}/attachments/{attachment_id}/download",
            headers=self._auth_headers(),
            timeout=30,
        ) as response:
            response.raise_for_status()
            with open(save_path, "wb") as out_file:
                out_file.writelines(response.iter_bytes())

    # ------------------------------------------- teams and users (Nick2 style)

    def _request(
        self, method: str, path: str, *, json: dict | None = None, params: dict | None = None
    ):
        """Send one signed-in request and return the decoded JSON reply (None if
        empty). Every failure is raised as ``ApiError`` with a readable message.
        """
        try:
            response = self._http.request(
                method,
                f"{self.base_url}{path}",
                json=json,
                params=params,
                headers=self._auth_headers(),
            )
        except httpx.TimeoutException:
            raise ApiError(_timeout_message(self.base_url)) from None
        except httpx.TransportError:
            raise ApiError(_unreachable_message(self.base_url)) from None
        if response.is_success:
            return response.json() if response.content else None
        raise ApiError(_error_message(response), response.status_code)

    def me(self) -> dict:
        """You as the server knows you now, role included (it may have changed)."""
        return self._request("GET", "/people/me")

    def list_teams(self) -> list[dict]:
        """Teams you belong to (admins: every team), each with lead and member count."""
        return self._request("GET", "/teams")

    def get_team(self, team_id: int) -> dict:
        """One team with its full member list."""
        return self._request("GET", f"/teams/{team_id}")

    def create_team(self, name: str) -> dict:
        """Create a team; you become its lead. Admins and project leads only."""
        return self._request("POST", "/teams", json={"name": name})

    def rename_team(self, team_id: int, name: str) -> dict:
        """Rename a team (its lead or an admin)."""
        return self._request("PATCH", f"/teams/{team_id}", json={"name": name})

    def delete_team(self, team_id: int) -> None:
        """Delete a team (its lead or an admin)."""
        self._request("DELETE", f"/teams/{team_id}")

    def add_member(self, team_id: int, email: str) -> dict:
        """Add someone to a team by their email."""
        return self._request("POST", f"/teams/{team_id}/members", json={"email": email})

    def remove_member(self, team_id: int, user_id: int) -> None:
        """Remove someone, or leave the team when ``user_id`` is your own id."""
        self._request("DELETE", f"/teams/{team_id}/members/{user_id}")

    def change_lead(self, team_id: int, user_id: int) -> dict:
        """Make another member the team's lead."""
        return self._request("PUT", f"/teams/{team_id}/lead", json={"user_id": user_id})

    def list_users(self) -> list[dict]:
        """Every account with its role (admins only)."""
        return self._request("GET", "/users")

    def set_role(self, user_id: int, role: str) -> dict:
        """Change someone's role (admins only, never your own)."""
        return self._request("PUT", f"/users/{user_id}/role", json={"role": role})

    # ------------------------------------- projects, tasks, Gantt, dashboard

    def list_projects(self, team_id: int) -> list[dict]:
        """A team's projects, active first, each with its task counts."""
        return self._request("GET", f"/teams/{team_id}/projects")

    def create_project(
        self,
        team_id: int,
        name: str,
        description: str | None = None,
        lead_id: int | None = None,
    ) -> dict:
        """Create a project in a team (its lead or an admin), optionally with a project lead."""
        body = {"name": name, "description": description}
        if lead_id is not None:
            body["lead_id"] = lead_id
        return self._request("POST", f"/teams/{team_id}/projects", json=body)

    def get_project(self, project_id: int) -> dict:
        """One project with its task counts, completion and lead."""
        return self._request("GET", f"/projects/{project_id}")

    def update_project(self, project_id: int, **changes) -> dict:
        """Change any of ``name``, ``description``, ``status`` (team lead, admin or the
        project's lead) or ``lead_id`` (team lead or admin)."""
        return self._request("PATCH", f"/projects/{project_id}", json=changes)

    def delete_project(self, project_id: int) -> None:
        """Delete a project with all its tasks (lead or admin)."""
        self._request("DELETE", f"/projects/{project_id}")

    def list_tasks(self, project_id: int) -> list[dict]:
        """A project's tasks, soonest due first."""
        return self._request("GET", f"/projects/{project_id}/tasks")

    def get_task(self, task_id: int) -> dict:
        """One task with its subtasks."""
        return self._request("GET", f"/tasks/{task_id}")

    def create_task(self, project_id: int, **fields) -> dict:
        """Create a task: ``title`` plus any of ``description``, ``assignee_id``,
        ``start_date``, ``due_date`` (ISO strings) and ``status``."""
        return self._request("POST", f"/projects/{project_id}/tasks", json=fields)

    def update_task(self, task_id: int, **changes) -> dict:
        """Change only the fields given; ``None`` clears assignee, dates or description."""
        return self._request("PATCH", f"/tasks/{task_id}", json=changes)

    def delete_task(self, task_id: int) -> None:
        """Delete a task and its subtasks (lead or admin)."""
        self._request("DELETE", f"/tasks/{task_id}")

    def create_subtask(self, task_id: int, **fields) -> dict:
        """Add a subtask; returns the parent task."""
        return self._request("POST", f"/tasks/{task_id}/subtasks", json=fields)

    def update_subtask(self, subtask_id: int, **changes) -> dict:
        """Change a subtask; returns the parent task."""
        return self._request("PATCH", f"/subtasks/{subtask_id}", json=changes)

    def delete_subtask(self, subtask_id: int) -> None:
        """Delete a subtask (lead or admin)."""
        self._request("DELETE", f"/subtasks/{subtask_id}")

    def add_dependency(self, task_id: int, depends_on_id: int) -> dict:
        """Make a task wait on another task in the same project."""
        return self._request(
            "POST", f"/tasks/{task_id}/dependencies", json={"depends_on_id": depends_on_id}
        )

    def remove_dependency(self, task_id: int, depends_on_id: int) -> dict:
        """Remove a dependency; returns the task."""
        return self._request("DELETE", f"/tasks/{task_id}/dependencies/{depends_on_id}")

    def get_gantt(self, project_id: int) -> dict:
        """Everything the project's Gantt chart draws (see server/schemas/gantt.py)."""
        # This computer's date: where the today line goes, whatever the host's is.
        return self._request(
            "GET", f"/projects/{project_id}/gantt", params={"today": date.today().isoformat()}
        )

    def get_dashboard(self) -> dict:
        """Statistics across your teams (see server/schemas/dashboard.py), with
        "due soon" counted from this computer's date."""
        return self._request("GET", "/dashboard", params={"today": date.today().isoformat()})

    # ----------------------------------------------------------- meetings

    def create_chat_meeting(self, conversation_id: int, **fields) -> dict:
        """Start (no ``starts_at``) or schedule a meeting in a chat; you host it."""
        return self._request("POST", f"/conversations/{conversation_id}/meetings", json=fields)

    def create_team_meeting(self, team_id: int, **fields) -> dict:
        """Start or schedule a meeting for a team, in its team chat; you host it."""
        return self._request("POST", f"/teams/{team_id}/meetings", json=fields)

    def list_chat_meetings(self, conversation_id: int) -> list[dict]:
        """Every meeting in a chat you're in, oldest first."""
        return self._request("GET", f"/conversations/{conversation_id}/meetings")

    def list_upcoming_meetings(self) -> list[dict]:
        """Meetings you can see that aren't cancelled or over, soonest first."""
        return self._request("GET", "/meetings/upcoming")

    def respond_to_meeting(self, meeting_id: int, response: str) -> dict:
        """Accept, tentatively accept or decline (see shared/meetings.py)."""
        return self._request("PUT", f"/meetings/{meeting_id}/response", json={"response": response})

    def update_meeting(self, meeting_id: int, **changes) -> dict:
        """Change a meeting's title, starts_at, duration_minutes or reminder_minutes
        (host or admin only)."""
        return self._request("PATCH", f"/meetings/{meeting_id}", json=changes)

    def cancel_meeting(self, meeting_id: int) -> dict:
        """Cancel a meeting you host (admins: any team meeting)."""
        return self._request("POST", f"/meetings/{meeting_id}/cancel")

    def meeting_join_link(self, meeting_id: int) -> str:
        """The Jitsi link to open; refused if the meeting is cancelled or over."""
        return self._request("GET", f"/meetings/{meeting_id}/join")["url"]

    # ------------------------------------------- project files (2026-11-28)

    def _download_to(self, path: str, save_path: Path, params: dict | None = None) -> bool:
        """Stream a signed-in GET into ``save_path``. False (and no file) for 204.

        Written to a temporary name first and renamed at the end, so a broken
        download never leaves half a file under the real name.
        """
        save_path = Path(save_path)
        partial = save_path.with_name(save_path.name + ".partial")
        try:
            with self._http.stream(
                "GET",
                f"{self.base_url}{path}",
                params=params,
                headers=self._auth_headers(),
                timeout=FILE_TRANSFER_TIMEOUT,
            ) as response:
                if response.status_code == 204:
                    return False
                if not response.is_success:
                    response.read()
                    raise ApiError(_error_message(response), response.status_code)
                with open(partial, "wb") as out:
                    out.writelines(response.iter_bytes())
        except httpx.TimeoutException:
            partial.unlink(missing_ok=True)
            raise ApiError(_timeout_message(self.base_url)) from None
        except httpx.TransportError:
            partial.unlink(missing_ok=True)
            raise ApiError(_unreachable_message(self.base_url)) from None
        os.replace(partial, save_path)
        return True

    def _upload_file(self, path: str, field: str, file_path: Path):
        """A signed-in multipart POST of one file; returns the decoded JSON reply."""
        try:
            with open(file_path, "rb") as file_obj:
                response = self._http.post(
                    f"{self.base_url}{path}",
                    files={field: (Path(file_path).name, file_obj, "application/octet-stream")},
                    headers=self._auth_headers(),
                    timeout=FILE_TRANSFER_TIMEOUT,
                )
        except httpx.TimeoutException:
            raise ApiError(_timeout_message(self.base_url)) from None
        except httpx.TransportError:
            raise ApiError(_unreachable_message(self.base_url)) from None
        if response.is_success:
            return response.json()
        raise ApiError(_error_message(response), response.status_code)

    def get_project_files(self, project_id: int) -> dict:
        """Whether project files work on the server, its newest version, and each
        task's folder (``{git_available, head, task_folders}``)."""
        return self._request("GET", f"/projects/{project_id}/files")

    def download_project_bundle(self, project_id: int, have: str | None, save_path: Path) -> bool:
        """Pull: save the versions after ``have`` as a bundle file. False if up to date."""
        params = {"have": have} if have else None
        return self._download_to(f"/projects/{project_id}/files/bundle", save_path, params)

    def push_project_bundle(self, project_id: int, bundle_path: Path) -> dict:
        """Push: send a bundle of new versions; returns how it went (``outcome`` ...)."""
        return self._upload_file(f"/projects/{project_id}/files/push", "bundle", bundle_path)

    def list_conflicts(self) -> list[dict]:
        """Waiting conflicts you may decide, and your own pushes waiting on a lead."""
        return self._request("GET", "/conflicts")

    def get_conflict(self, conflict_id: int) -> dict:
        """A conflict and both versions of each of its files, as they stand now."""
        return self._request("GET", f"/conflicts/{conflict_id}")

    def compare_conflict_file(self, conflict_id: int, path: str) -> dict:
        """The two versions of one file compared (wording and formatting)."""
        return self._request("GET", f"/conflicts/{conflict_id}/compare", params={"path": path})

    def download_conflict_file(
        self, conflict_id: int, side: str, path: str, save_path: Path
    ) -> None:
        """Save one version (``side``: "current" or "incoming") of a conflicted file."""
        self._download_to(f"/conflicts/{conflict_id}/file", save_path, {"path": path, "side": side})

    def download_conflict_pages(
        self, conflict_id: int, side: str, path: str, save_path: Path
    ) -> None:
        """Save one version of a conflicted file as a PDF of its pages."""
        self._download_to(
            f"/conflicts/{conflict_id}/pages", save_path, {"path": path, "side": side}
        )

    def resolve_conflict(self, conflict_id: int, choices: list[dict]) -> dict:
        """Decide every file: ``choices`` are ``{path, keep, current_oid, incoming_oid}``."""
        return self._request("POST", f"/conflicts/{conflict_id}/resolve", json={"choices": choices})
