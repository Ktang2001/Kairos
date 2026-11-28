# Kairos

Kairos is a centralized team project-management and **collaboration** desktop application created by Technical Difficulties

Most small teams and student groups manage projects across a fragmented, chaotic patchwork of tools—chat apps for discussions, shared drives for files, spreadsheets for deadlines, and separate boards for tasks. This leads to missed deadlines, duplicated effort, and lost resources.

## Download

Installers for Windows and Linux are on the [Releases page](https://github.com/Ktang2001/Kairos/releases):
**Kairos** for everyone, and **Kairos Server** for the one person who hosts. Each release's
notes say which file to pick and how to set up. Making a release: [docs/RELEASING.md](docs/RELEASING.md).

## Requirements (running from the source code)

- Python 3.11 or newer, then `pip install -e ".[dev]"` (the server's document-comparison
  libraries are included).
- **Git** on every computer (the host needs 2.38 or newer, each person's computer 2.28 or
  newer) for project files: [git-scm.com](https://git-scm.com). Without it everything else
  in Kairos still works; the Files tab explains how to install it.
- **LibreOffice** on the hosting computer, optional: only the "Page pictures" view of the
  Conflicts page needs it ([libreoffice.org](https://www.libreoffice.org)).

After pulling new code, upgrade the host's database before starting the server:
`alembic -c server/db/alembic.ini upgrade head`.

## Project files

Each project has a folder of documents (Word, Excel, PowerPoint, or the LibreOffice
equivalents), with a folder for each task, kept on the server and on each person's computer.
On the Projects screen's **Files** tab: choose where your project folders go, **Get project
files**, then **Save version** as you work, **Push** to share, **Pull** to get others'
changes, and pick any saved version to open or restore it. If two people change the same
file, nothing is overwritten: the team's lead, the project's lead or an admin compares the
two versions on the **Conflicts** page and chooses which to keep (or keeps both).

