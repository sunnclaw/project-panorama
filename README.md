# Project Panorama

English · [简体中文](README.zh-CN.md)

A local dashboard for the projects on your machine, set up and kept up to date by your coding agent (Claude Code, Codex, Gemini or any other). Give your agent the link to this repository and it installs the dashboard, sorts your repos into projects and opens it for you. It scans your git repos for the numbers (commits, unpushed commits, uncommitted files) and puts them next to what only you know: each project's status, milestones, one ordered list of to-dos and a timeline of what happened. From those it answers three questions: what is on your plate, what to push next, and what is stuck.

Zero dependencies: Python 3.9+ and git, one script, one HTML template. Open the generated page by double-clicking it to look; run a small local server when you want to edit on the page.

![Demo screenshot](docs/demo.png)

## Features

- **Projects, not repos.** A project can link several repos, plain folders without git, or nothing yet. Every worktree of a linked repo counts automatically, and commits are never counted twice.
- **Board** with five statuses: Idea, Active, Paused, Done, Dropped. Done and Dropped are folded away. An **active limit** (3 by default) warns you when you have started too much.
- **One ordered to-do list per project.** Each to-do says who does it: you, your agent, or someone else (external, such as a store review). The first open to-do that you or the agent can do is the project's **next step**; there is no separate field to keep in sync.
- **Blockers** are to-dos marked as blocking. The Blockers module groups them by who the project is waiting on, with those waiting on you first, and the board card says "Blocked · waiting on you". A blocked project still counts as active.
- **Focus.** You order the active projects by hand; the first one is your focus. **Do now** has two columns, one for you and one for your agent, each with the first open to-do of every active project in that order.
- **Needs review** lists stalled projects (no commits and no events for 14 days by default), active projects with no open to-do, and every active project when you are over the limit.
- **Timeline.** Status changes, decisions, finished milestones and to-dos are recorded as events, with who recorded them (you or your agent) and an optional reason.
- **Editing on the page** while `serve.py` runs: create, rename and delete projects, link repos and folders, add, rename and remove milestones, change status, add a to-do, drag to-dos into order, mark a to-do as blocking, drag the cards in the Active column to set the focus, drag a card to another column to change its status, check off to-dos and milestones, record a decision. Press and drag the whole row or card; from the keyboard, select it and press Alt + ↑ / ↓. Dropping a project, going over the active limit or marking a project done with open items asks for confirmation first.
- **Repos page**: a topology of which repos and worktrees each project links, your repos with the project each belongs to, repos that belong to no project yet (turn one into a project, or add it to a project, in one click), and others' repos (downloaded for reference), which never count in any number. A repo belongs to at most one project.
- **Tour**: the first open walks you through the board in a few steps. Play it again from Settings.
- **Settings page**: board name, language, active limit, stalled days, folders to scan, your accounts, update check and changelog.
- **English, 简体中文 and 繁體中文.** The page follows your browser's language unless you pick one in Settings.
- **Daily pass** (optional): your agent goes through your projects every morning, updates them and writes a short briefing with its suggestions, shown at the top of the overview. See [docs/daily-briefing-prompt.md](docs/daily-briefing-prompt.md).
- Charts, modules you can drag, resize, remove and add (any module can go on any page), three colour schemes, each in light and dark, and calm motion that turns off when your system asks for reduced motion.

## Try the demo

Open the [online demo](https://dazaiosamu.me/project-panorama/), or build it yourself:

```bash
python3 collect.py --demo
```

Then open `demo.html` in your browser. The demo uses made-up projects, events and repos from `demo.json`. It does not read your data folder or any real repo.

## Use it

### With your agent (recommended)

Tell your coding agent:

> Install and start https://github.com/sunsunosamu/project-panorama

It follows [docs/agent-guide.md](docs/agent-guide.md): it downloads the code, finds the folders where your repos live and your accounts, creates a project for each repo you work on (active if it had commits in the last 30 days, paused otherwise), starts the local server and opens the dashboard. A short tour shows you around and says what it set up. It also asks once whether you want the daily pass. Anything it got wrong you fix on the page.

### By hand

1. Get the code: `git clone https://github.com/sunsunosamu/project-panorama.git`, or download the zip of the latest release.
2. Start the local server:

   ```bash
   python3 serve.py
   ```

   It opens `http://127.0.0.1:8765/` in your browser. On first run it creates your data folder and takes you to Settings: add the folders where your projects live (repos up to two levels down are found) and your GitHub accounts, then save.
3. Add your projects: on the Repos page, turn each unassigned repo into a project with one click, or use **New project** on the Projects page. Open a project to rename it, link more repos or folders, or delete it.

Stop the server with Ctrl+C.

### Read-only mode

You don't need the server just to look. `python3 collect.py` scans your repos and writes `index.html` into the data folder; double-click it to open it. That page is read-only and says so at the top. While the server runs, every edit also rewrites `index.html`, so the double-click version stays current.

### Where your data lives

Your data is kept outside the code folder, in `~/.project-panorama/`, so updating, re-downloading or deleting the code never touches it ([ADR 0001](docs/adr/0001-data-outside-code-folder.md)):

| File | What's in it |
|---|---|
| `settings.json` | Settings from the Settings page, and the order of your active projects |
| `projects.json` | Your projects: status, linked paths, milestones, and the ordered to-dos (who does each, and whether it is blocking) |
| `events.jsonl` | Timeline events, one JSON object per line, append only |
| `index.html` | The generated read-only page |
| `briefings/` | Daily briefings, if the daily pass is on |
| `about-you.md` | What the daily pass has learned about how you work, if it is on. You can read and edit it |

The exact format is documented at the top of [`collect.py`](collect.py). To keep the data somewhere else (a cloud drive, another disk), pass `--data` to both scripts:

```bash
python3 serve.py --data ~/Dropbox/panorama
python3 collect.py --data ~/Dropbox/panorama
```

The path can only be given on the command line, because the settings themselves live in that folder. `serve.py --port <port>` changes the port.

To back up your data with history, make the data folder a git repo (`git init` in it). The daily briefing then commits it once at the end of each run. If it isn't a git repo, nothing happens.

**Upgrading from v0.1:** if there is a `notes.json` in the code folder and the data folder has no projects yet, it is imported once on first run (folders to scan, accounts, projects, milestones, to-dos and blockers). The original file is kept and not read again.

**Upgrading from v0.3 to v0.4:** the format of `projects.json` changed. Projects no longer have a separate next step or a list of blockers: the old next step becomes the first to-do, and each old blocker becomes a blocking to-do for you. This happens by itself the first time v0.4 reads your data. Before it writes anything, it saves your file as `projects.backup-<date>.json` in the data folder. If your agent keeps the data, give it the new [daily briefing prompt](docs/daily-briefing-prompt.md), so it stops writing the old fields.

### The local server

`serve.py` uses only the Python standard library and listens on `127.0.0.1` only, so other machines on your network can't reach it. It re-reads the data files on every request, so changes your agent makes to the files show up on the next reload. The page opens at once with the repo numbers from the last scan, then scans again in the background and swaps in the new numbers when they differ. This is a deliberate change from the earlier "no server" design: you can still just double-click the page, and the server is an optional process that adds editing ([ADR 0002](docs/adr/0002-local-server-for-editing.md)).

## Let your agent keep it up to date

The data files are a contract that any agent can read and write directly ([docs/agent-guide.md](docs/agent-guide.md)). If you said yes to the daily pass during setup, your agent has already set the prompt in [docs/daily-briefing-prompt.md](docs/daily-briefing-prompt.md) as a scheduled task; you can also set it up yourself in Claude Code, Codex, or anything that can run a prompt on a schedule. Every morning it looks at what changed in your repos and sessions, updates statuses, checks off finished to-dos, keeps the to-dos in order with the right blocking marks, adds to-dos that came up, records events as the agent, refreshes the page and writes a briefing in the language from your settings. The briefing opens with your focus project's next step and what is waiting on you. The agent never changes the order of your active projects: the focus is yours to set. On Mondays it adds a review of everything in Needs review. It ends with up to three suggestions for moving your projects forward, and keeps notes in `about-you.md` on what you take up and what you correct, so its suggestions fit you better over time. After the first pass it never creates a project on its own: when it finds an active repo that belongs to no project, it proposes one in the briefing, and you create it with one click ([ADR 0006](docs/adr/0006-agent-led-first-pass.md)).

## Updates and privacy

The Settings page shows the installed version and its changelog, which works offline.

While `serve.py` runs, it checks for a new version at most once a day. A check is one HTTPS request to GitHub's API for the latest release of this repository; it only reads the version number, the release notes and the zip link. Nothing about your computer, projects or data is sent (GitHub sees the request itself, like any web request). The static page never checks. You can turn automatic checks off in Settings and use **Check now** instead.

The online demo (and only the online demo) counts anonymous visits for its [VibeFriends](https://vibefriends.com/products/cmxe1elti00ql01nmpcgzodp8) page: a random visitor ID and a page view, no cookies, and nothing at all when your browser sends Do Not Track or Global Privacy Control. The dashboard you run yourself never loads it.

Updating is up to you: run `git pull` in the code folder, or download the zip and replace the code folder. Your data folder is not touched.

## Files

| File | Purpose |
|---|---|
| `collect.py` | Scans repos, reads the data folder, derives the next steps, Do now, Blockers and Needs review, fills the template |
| `serve.py` | Local server for editing and update checks |
| `template.html` | The whole page UI |
| `strings.json` | UI text in English, Simplified Chinese and Traditional Chinese |
| `changelog.json` | Changelog shown on the Settings page |
| `demo.json` | Made-up data for `--demo` |
| `docs/agent-guide.md` | How an agent installs and sets it up, and the data contract |
| `docs/daily-briefing-prompt.md` | The daily pass prompt |
| `docs/adr/` | Design decisions |
| `GLOSSARY.md` | Terms used in the UI and code |
| `test_*.py` | Tests: `python -m unittest discover -v` |

## Known limitations

- Repos are searched up to two levels below each scanned folder; inside a repo nothing more is searched (submodules aren't listed separately).
- Several worktrees of one repo each get a row, but their commits are counted once.
- "Unpushed commits" counts commits on the current branch that no remote has; a repo without a remote shows "No remote".
- A fork whose `origin` is your account counts as yours.
- If the page and your agent write `projects.json` at the same moment, the later write wins. Files are never left half-written.
- The layout is saved in the browser's localStorage, so another browser or cleared site data shows the default layout.

## License

Source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE). You may use, change and share it for free for personal use, study, research, hobby projects and noncommercial organizations. Commercial use needs a separate license.

For commercial use or a customized version, add me on WeChat:

<img src="docs/wechat-qr.jpg" alt="WeChat QR code" width="200">

Versions up to and including v0.2.1 were released under the MIT License, and those copies stay under MIT.
