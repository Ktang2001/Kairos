# Kairos

Kairos is a centralized team project-management and **collaboration** desktop application created by Technical Difficulties


## Download

Installers for Windows and Linux are on the [Releases page](https://github.com/Ktang2001/Kairos/releases):
**Kairos** for everyone, and **Kairos Server** for the one person who hosts. Each release's
notes say which file to pick and how to set up. Making a release: [docs/RELEASING.md](docs/RELEASING.md).

## Running from the source code

Kairos runs on **Windows** and **Linux** with Python 3.11 or newer. One person runs the **server** (it holds the data); everyone, including that person, uses the **client** to sign in.

### Requirements

- Python 3.11 or newer (the server's document-comparison libraries are installed with Kairos).
- **Git** on every computer (the host needs 2.38 or newer, each person's computer 2.28 or
  newer) for project files: [git-scm.com](https://git-scm.com). Without it everything else
  in Kairos still works; the Files tab explains how to install it.
- **LibreOffice** on the hosting computer, optional: only the "Page pictures" view of the
  Conflicts page needs it ([libreoffice.org](https://www.libreoffice.org)).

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

`kairos-upgrade-db` creates the database (`server/db/kairos.db`) or brings it up to date, saving a copy of the old one next to it first (`kairos.db.bak-<date>`). Run it again after pulling new code; the server refuses to start on an out-of-date database and says so. (`alembic -c server/db/alembic.ini upgrade head` does the same without the copy.)

### Run

With the virtual environment active, the commands are the same on both systems:

| Command | What it does |
|---|---|
| `kairos-server` | Opens the server window: click **Start Server**, and it shows the address teammates connect to. |
| `kairos-client` | Opens the app. Pick a server found on your network (or add one by address), then sign in or create an account. |
| `kairos-server-headless` | Runs the server with no window, for a machine without a display. Options: `--host`, `--port` (default port 8000). Stop with Ctrl+C. |
| `kairos-upgrade-db` | Creates or updates the database to the newest version. |

Without installing, `python -m server.gui` and `python -m client.main` do the same as `kairos-server` and `kairos-client`.

### Run the tests

```bash
pip install -e ".[dev]"
pytest
```

On Linux without a display, run `QT_QPA_PLATFORM=offscreen pytest`.

## Using the app

- **Dashboard:** your open work and deadlines, a calendar, **Team Progress** (completion, on-time rate, tasks finished per week, a meter per project) and **Team Workload** (open tasks per person).
- **Teams:** create a team (project leads and admins), add members by typing part of their name or email, hand over the lead, leave.
- **Projects:** a task list you can search, filter (overdue, due soon, unassigned, by status) and sort by any column, including **Progress**. Tick a row to mark it done, or type a title in **Quick add** and press Enter. Open a task to edit its details, completion slider, dependencies and subtasks; **Assign to me** is one click. The **Gantt** tab shows the timeline and the **Files** tab the project's documents.
- **Conflicts:** files two people changed, for a lead to compare and decide (see Project files below).
- **Users** (admins): every account, with a search, a role filter, and a key of what each role can do.
- **Shortcuts** on the Projects page: **F5** refresh, **Ctrl+N** new task, **Ctrl+F** search tasks.

## Meetings

Start or schedule a Jitsi video meeting from any chat (**Meeting...**), from a team (**New team meeting...** on the Teams page) or from the Dashboard (**New meeting...**). Everyone in the chat - or on the team - is invited and can Accept, mark Tentative or Decline; the person who created the meeting is its host, and only they (or an admin) can cancel it. Upcoming meetings are listed on the Dashboard with a **Join** button and shown in blue on its calendar.

Meetings open in your web browser on [meet.jit.si](https://meet.jit.si). Jitsi asks whoever opens a meeting room first to sign in (Google, GitHub or Facebook) and makes them the meeting's moderator - the one who can mute people, turn on the lobby or remove someone. Your browser remembers that sign-in; use **Profile → Sign in to Jitsi...** to do it before your first meeting, and set the name you join with and whether you join muted or with your camera off. An admin can point Kairos at a different Jitsi server in **Server Settings**.

## Project files

Each project has a folder of documents (Word, Excel, PowerPoint, or the LibreOffice
equivalents), with a folder for each task, kept on the server and on each person's computer.
On the Projects screen's **Files** tab: choose where your project folders go, **Get project
files**, then **Save version** as you work, **Push** to share, **Pull** to get others'
changes, and pick any saved version to open or restore it. If two people change the same
file, nothing is overwritten: the team's lead, the project's lead or an admin compares the
two versions on the **Conflicts** page and chooses which to keep (or keeps both).

