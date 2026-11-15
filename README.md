# Kairos

Kairos is a centralized team project-management and **collaboration** desktop application created by Technical Difficulties

Most small teams and student groups manage projects across a fragmented, chaotic patchwork of tools—chat apps for discussions, shared drives for files, spreadsheets for deadlines, and separate boards for tasks. This leads to missed deadlines, duplicated effort, and lost resources.

## Getting started

Kairos runs on **Windows** and **Linux** with Python 3.11 or newer. One person runs the **server** (it holds the data); everyone, including that person, uses the **client** to sign in.

### Install (once)

Windows (PowerShell):

```powershell
py -3 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
kairos-upgrade-db
```

Linux (bash):

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
kairos-upgrade-db
python scripts/install_linux_desktop_entries.py   # optional: taskbar icons
```

`kairos-upgrade-db` creates the database (`server/db/kairos.db`) or brings it up to date. Run it again after pulling changes that add migrations; the server refuses to start on an out-of-date database and says so. Back up `kairos.db` first if it holds data you care about.

### Run

With the virtual environment active, the commands are the same on both systems:

| Command | What it does |
|---|---|
| `kairos-server` | Opens the server window: click **Start Server**, and it shows the address teammates connect to. |
| `kairos-client` | Opens the app. Pick a server found on your network (or add one by address), then sign in or create an account. |
| `kairos-server-headless` | Runs the server with no window, for a machine without a display. Options: `--host`, `--port` (default port 8000). Stop with Ctrl+C. |
| `kairos-upgrade-db` | Updates the database to the newest version. |

Without installing, `python -m server.gui` and `python -m client.main` do the same as `kairos-server` and `kairos-client`.

### Using the app

- **Dashboard:** your open work and deadlines, a calendar, **Team Progress** (completion, on-time rate, tasks finished per week, a meter per project) and **Team Workload** (open tasks per person).
- **Teams:** create a team (project leads and admins), add members by typing part of their name or email, hand over the lead, leave.
- **Projects:** a task list you can search, filter (overdue, due soon, unassigned, by status) and sort by any column. Tick a row to mark it done, or type a title in **Quick add** and press Enter. Open a task to edit its details, dependencies and subtasks; **Assign to me** is one click. The **Gantt** tab shows the timeline.
- **Users** (admins): every account, with a search, a role filter, and a key of what each role can do.
- **Shortcuts** on the Projects page: **F5** refresh, **Ctrl+N** new task, **Ctrl+F** search tasks.

### Run the tests

```bash
pip install -e ".[dev]"
pytest
```

On Linux without a display, run `QT_QPA_PLATFORM=offscreen pytest`.

## Meetings

Start or schedule a Jitsi video meeting from any chat (**Meeting...**), from a team (**New team meeting...** on the Teams page) or from the Dashboard (**New meeting...**). Everyone in the chat - or on the team - is invited and can Accept, mark Tentative or Decline; the person who created the meeting is its host, and only they (or an admin) can cancel it. Upcoming meetings are listed on the Dashboard with a **Join** button and shown in blue on its calendar.

Meetings open in your web browser on [meet.jit.si](https://meet.jit.si). Jitsi asks whoever opens a meeting room first to sign in (Google, GitHub or Facebook) and makes them the meeting's moderator - the one who can mute people, turn on the lobby or remove someone. Your browser remembers that sign-in; use **Profile → Sign in to Jitsi...** to do it before your first meeting, and set the name you join with and whether you join muted or with your camera off. An admin can point Kairos at a different Jitsi server in **Server Settings**.
