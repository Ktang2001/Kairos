"""Tests for the admin Users page's search, role filter, counts and role key
(context.md goal #2). No server: the view model is filled directly."""

import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from client.viewmodels.session import Session
from client.viewmodels.users_viewmodel import UsersViewModel
from client.views.users_view import UsersView, role_counts, user_matches
from shared.roles import (
    ALL_ROLES,
    ROLE_ADMIN,
    ROLE_DESCRIPTIONS,
    ROLE_DISPLAY_NAMES,
    ROLE_MEMBER,
    ROLE_PROJECT_LEAD,
)

ME = {"id": 1, "name": "Nick", "email": "nick@example.com", "role": ROLE_ADMIN}
USERS = [
    ME,
    {"id": 2, "name": "Lena Park", "email": "lena@example.com", "role": ROLE_PROJECT_LEAD},
    {"id": 3, "name": "Max", "email": "max@uni.edu", "role": ROLE_MEMBER},
    {"id": 4, "name": "Olga", "email": "olga@uni.edu", "role": ROLE_MEMBER},
]


class _NoClient:
    """Nothing in these tests should reach the server."""

    base_url = "http://127.0.0.1:9"
    token = "t"


@pytest.fixture
def view(qtbot: QtBot) -> UsersView:
    viewmodel = UsersViewModel(Session(client=_NoClient(), user=dict(ME)))
    page = UsersView(viewmodel)
    qtbot.addWidget(page)
    viewmodel.users = list(USERS)
    viewmodel.users_changed.emit(viewmodel.users)
    return page


def test_every_role_has_a_description() -> None:
    assert set(ROLE_DESCRIPTIONS) == set(ALL_ROLES)
    assert all(text.strip() for text in ROLE_DESCRIPTIONS.values())


def test_the_key_says_what_each_role_can_do(view: UsersView) -> None:
    for role in ALL_ROLES:
        assert view.role_key_labels[role].text() == ROLE_DESCRIPTIONS[role]


def test_each_role_box_explains_the_current_role_and_each_choice(view: UsersView) -> None:
    box = view.role_box(3)
    assert box.toolTip() == ROLE_DESCRIPTIONS[ROLE_MEMBER]
    for index, role in enumerate(ALL_ROLES):
        assert box.itemText(index) == ROLE_DISPLAY_NAMES[role]
        assert box.itemData(index, Qt.ItemDataRole.ToolTipRole) == ROLE_DESCRIPTIONS[role]


def test_the_counts_line(view: UsersView) -> None:
    assert view.count_label.text() == "4 people: 1 admin, 1 project lead, 2 members"


def test_search_by_name_or_email(view: UsersView) -> None:
    view.search_input.setText("uni.edu")
    assert view.shown_user_ids() == [3, 4]
    assert view.count_label.text().startswith("Showing 2 of 4 people")
    view.search_input.setText("LENA park")
    assert view.shown_user_ids() == [2]
    view.search_input.clear()
    assert view.shown_user_ids() == [1, 2, 3, 4]


def test_filter_by_role(view: UsersView) -> None:
    view.role_filter.setCurrentIndex(view.role_filter.findData(ROLE_MEMBER))
    assert view.shown_user_ids() == [3, 4]
    view.search_input.setText("olga")
    assert view.shown_user_ids() == [4]


def test_the_filter_holds_when_the_list_reloads(view: UsersView) -> None:
    view.search_input.setText("max")
    view.viewmodel.users_changed.emit(view.viewmodel.users)
    assert view.shown_user_ids() == [3]


@pytest.mark.parametrize(
    ("users", "text"),
    [
        ([], "0 people"),
        ([USERS[2]], "1 person: 1 member"),
        (USERS[1:], "3 people: 1 project lead, 2 members"),
    ],
)
def test_role_counts(users: list[dict], text: str) -> None:
    assert role_counts(users) == text


def test_user_matches() -> None:
    assert user_matches(USERS[1], "", None)
    assert user_matches(USERS[1], "park lena", ROLE_PROJECT_LEAD)
    assert not user_matches(USERS[1], "park", ROLE_MEMBER)
    assert not user_matches(USERS[1], "max", None)
