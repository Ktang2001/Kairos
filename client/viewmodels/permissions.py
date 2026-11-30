"""Who may do what, as the screens need to know it to hide actions.

These mirror the server's rules (``server.services.team_service`` and the
``require_role`` checks) so the screens only *offer* what will work. They are
not the security boundary: the server re-checks every request regardless,
so a stale or wrong answer here can only hide a button, never grant access.
"""

from shared.roles import ROLE_ADMIN, ROLE_PROJECT_LEAD


def is_admin(me: dict) -> bool:
    """True for the app-wide admin role."""
    return me.get("role") == ROLE_ADMIN


def can_create_team(me: dict) -> bool:
    """Admins and project leads may create teams."""
    return me.get("role") in (ROLE_ADMIN, ROLE_PROJECT_LEAD)


def can_manage_team(me: dict, team: dict) -> bool:
    """Rename, delete, add/remove members, hand over the lead."""
    return is_admin(me) or team["lead"]["id"] == me.get("id")


def is_member(me: dict, team: dict) -> bool:
    """True if ``me`` is on ``team``."""
    return any(member["id"] == me.get("id") for member in team.get("members", []))


def can_leave_team(me: dict, team: dict) -> bool:
    """Members may leave; the lead must hand the lead over first."""
    return is_member(me, team) and team["lead"]["id"] != me.get("id")


def can_manage_users(me: dict) -> bool:
    """Only admins see the Users tab."""
    return is_admin(me)


def can_manage_projects(me: dict, team: dict) -> bool:
    """Create and delete a team's projects, and choose each one's lead: the
    team's lead or an admin."""
    return can_manage_team(me, team)


def leads_project(me: dict, project: dict | None) -> bool:
    """True if ``me`` is this project's own lead (``project["lead"]``)."""
    lead = (project or {}).get("lead")
    return lead is not None and lead["id"] == me.get("id")


def can_lead_project(me: dict, team: dict, project: dict | None) -> bool:
    """Rename, complete/reopen a project and resolve its file conflicts: the
    team's lead, an admin, or the project's own lead."""
    return can_manage_team(me, team) or leads_project(me, project)


def can_delete_tasks(me: dict, team: dict, project: dict | None = None) -> bool:
    """Delete tasks and subtasks: the team's lead, an admin, or the project's
    own lead. (Any member may create, edit and assign them.)"""
    return can_lead_project(me, team, project)
