# Releasing Kairos

How to put out a new version of Kairos and Kairos Server for Windows and Linux.
GitHub builds everything. You never need a Windows computer to build, but you
should have one to try the Windows installers before publishing.

## What gets built

GitHub Actions (`.github/workflows/build.yml`) does the building:

1. It runs the tests on Windows and Linux.
2. It builds each program with PyInstaller (`release/kairos.spec`).
3. It wraps them as installers (`release/build.py`):

| | Windows | Linux |
|---|---|---|
| Kairos | `Kairos-<version>-windows-x64-setup.exe` (Inno Setup) | `Kairos-<version>-linux-x86_64.AppImage` |
| Kairos Server | `Kairos-Server-<version>-windows-x64-setup.exe` | `Kairos-Server-<version>-linux-x86_64.AppImage` |

When it runs:

- **On every pull request:** the tests run and the installers are built. Download them from the run's **Artifacts** section to try them.
- **When you push a tag like `v0.2.0`:** the same, then a **draft pre-release** is created with the installers and a `SHA256SUMS.txt` attached. Only people with write access can see a draft.

## Making a release

1. **Merge everything that should be in it into `main`**, through pull requests as usual.

2. **Pick the version number.** Use `MAJOR.MINOR.PATCH`: bump PATCH for fixes only, MINOR for new features, and MAJOR for big or incompatible changes. Put the new number in **both** of these files (a test checks that they match):
   - `pyproject.toml`: `version = "0.2.0"`
   - `shared/version.py`: `VERSION = "0.2.0"`

3. **Write the release notes** in `release/notes/v0.2.0.md`. They're for the people downloading Kairos, not the team. Copy the previous version's file and change what's new. The release can't be created without this file.

4. **Merge steps 2 and 3 into `main`** with a pull request.

5. **Tag `main` and push the tag:**

   ```bash
   git switch main
   git pull
   git tag -a v0.2.0 -m "Kairos 0.2.0"
   git push origin v0.2.0
   ```

   The tag must be `v` plus the version from step 2. The build stops if they differ.

6. **Wait for the build.** It takes about 20 minutes. Watch it on GitHub under **Actions**, or run `gh run watch`. When it's done, the draft appears under **Releases**.

7. **Try the installers before publishing.** On a real Windows PC and a real Linux PC:
   - Install both programs and start Kairos Server.
   - Sign up, and make yourself an admin in the server window.
   - Connect from the other computer.
   - Create a team, a project and a task, then push and pull a document on the Files tab.
   - If something's wrong: delete the draft and the tag, fix it, and start again from step 1 (see "Undoing a release" below).

8. **Publish.** Open the draft on GitHub, read the notes once more, and click **Publish release**. A draft is marked as a pre-release; untick that for a stable release.

## Undoing a release

To remove a draft or release and its tag:

```bash
gh release delete v0.2.0 --cleanup-tag
git tag -d v0.2.0
```

Never reuse a version number that has been published; bump PATCH instead.

## Building on your own computer

To try a build without GitHub:

```bash
pip install -e ".[build]"
python release/build.py --programs-only   # just the programs, in dist/
python release/build.py                   # the installers too, in dist/installers/
```

- **Linux:** the installers need `appimagetool` (version 1.9.1, from the AppImage project's GitHub releases) on the PATH, or `APPIMAGETOOL` set to it.
- **Windows:** they need Inno Setup 6.3 or newer.

Builds are for the system they're made on: Windows builds on Windows, Linux on Linux.

## How the installed programs differ from running the source

- **They keep their files in the person's own data folder,** not in `server/db/`:
  - `%LOCALAPPDATA%\Kairos\Server` and `~/.local/share/kairos-server` for the server;
  - `%LOCALAPPDATA%\Kairos\App` and `~/.local/share/kairos` for the app's log.

  See `shared/app_dirs.py` and `server/db/config.py`. Set `KAIROS_DATA_DIR` to choose the server's folder yourself.
- **Kairos Server creates or upgrades its own database** when it starts. It copies the old database to `kairos.db.bak-<date>` first (`server/db/upgrade.py`). Running from source, you still upgrade by hand with `alembic -c server/db/alembic.ini upgrade head`.
- **They have no console,** so their output goes to `kairos-server.log` (in the server's data folder) and `kairos.log`.
- **The first admin is made in the server window** ("Administrators" → "Make admin"), since there's no `python -m server.seed` to run.
- **`--start`** makes Kairos Server start serving as soon as it opens, for example to start it with the computer.

## Not done yet

- **Code signing.** Windows shows "Windows protected your PC" for unsigned programs. A code-signing certificate (roughly $100–400 a year) would remove that.
- **macOS builds.**
- **Automatic update checks.**
