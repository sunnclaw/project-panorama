# Agent guide

You are an agent (Claude Code, Codex, Gemini or any other) and the user asked you to install, set up or use Project Panorama. This page is for you. The user does as little as possible: you set everything up, then open the dashboard for them. Design background: [ADR 0006](adr/0006-agent-led-first-pass.md).

Project Panorama is a local dashboard. `collect.py` scans the user's git repos; the user's own data (settings, projects, timeline, briefings) lives in a data folder, `~/.project-panorama/` by default. `serve.py` serves the dashboard on `http://127.0.0.1:8765/` and lets the user edit on the page. Python 3.9+ and git are the only requirements; nothing to install with pip or npm.

On Windows, set `PYTHONIOENCODING=utf-8` before running the scripts so that paths with non-ASCII characters print correctly.

## 1. Install

1. Clone the repository into a folder the user keeps tools in, for example `~/project-panorama`: `git clone https://github.com/sunsunosamu/project-panorama.git`. If the user already has a copy, `git pull` in it instead.
2. Check `python3 --version` (or `python --version`) is 3.9 or newer and `git --version` works. If not, tell the user what is missing and stop.
3. From the code folder, run `python3 collect.py` once. It creates the data folder with default settings. It prints a line with zero repos: that is expected, there are no folders to scan yet.

The code folder holds code only. Never write the user's data into it.

## 2. First pass

Do the whole first pass before you open the dashboard: the user should see their projects, not an empty board or the settings page.

### 2.1 Fill in the settings

Edit `settings.json` in the data folder. Change only these keys and keep the rest:

- `roots`: the folders that hold the user's repos. Repos are found up to two levels below each root. Find where the user's repos are (their home folder, a `Dev` or `code` folder, other drives on Windows) and use the parent folders, not each repo. Leave out system folders and folders that only hold installed tools.
- `owners`: the user's GitHub (or other host) account names. Take them from `gh auth status`, `git config --global user.name` and the `origin` URLs of repos the user clearly wrote. Repos whose `origin` belongs to someone else are counted as "others' repos" and never become projects.
- `language`: `"en"`, `"zh-CN"` or `"zh-TW"`, matching the language the user talks to you in.

Write the file to a temporary file in the same folder and rename it over `settings.json`, so it is never half-written.

### 2.2 Read the facts

From the code folder run:

```bash
python3 collect.py --repos
```

It prints a JSON list, one entry per repo, with all worktrees of one repo merged into one entry, newest first:

| Field | Meaning |
|---|---|
| `name` | folder name of the main worktree |
| `paths` | every worktree of this repo |
| `owner` | account in the `origin` URL, or `null` |
| `mine` | `false` for others' repos: never make projects of these |
| `last`, `lastSubject` | date and subject of the latest commit |
| `commits30` | commits in the last 30 days, counted once for the whole repo |
| `projects` | ids of projects that already link it |

Add what you know yourself: your own memory of the user's work, recent session logs, and `git log` of the repos with activity.

### 2.3 Create the projects

A project is a piece of work the user is pushing forward; it is not the same as a repo. Create one project for each of the user's repos (`mine: true`, `projects: []`), with these exceptions:

- Several repos that are clearly parts of one piece of work (a front end and a back end, a repo and its docs site) become one project linking all of them.
- Repos that are not work of their own (a clone of the user's dotfiles, an empty test repo, a fork they never changed) get no project. Mention them in your summary.

For each project:

- `title`: a human name. The repo name is fine; a better name from the README or your memory is better.
- `tagline`: one sentence on what it is, if you can tell; otherwise `""`.
- `status`: `"active"` if `commits30 > 0`, otherwise `"paused"`.
- `paths`: the repo's `paths[0]`, which is its main worktree (linking one worktree links the whole repo), plus any other repo or plain folder that belongs to it.
- `milestones`: `[]`, unless the README or your memory clearly lists stages.
- `todos`: for an active project, add the next step as the first to-do when you can tell it from recent commits, open branches or your memory (`{"text": "...", "who": "you" | "agent", "done": false}`). Leave it empty when you can't tell; the dashboard then lists the project under Needs review.

The project id is the key in `projects.json`: lowercase ASCII letters, digits and hyphens, from the title (`"Cat Shop"` → `"cat-shop"`). If the title has no ASCII letters or digits, use `p-` and six random hex digits. Never reuse an id that already appears in `projects.json` or `events.jsonl` (a deleted project's events stay there); add `-2`, `-3` instead. Ids never change, even when the title does.

Write all projects to `projects.json` in one go (temporary file, then rename), with the active ones first, most recent first. Then append one event per project to `events.jsonl`, one JSON object per line:

```json
{"project": "cat-shop", "at": "2026-12-08T09:30:00", "by": "agent", "type": "projectCreated", "text": "Cat Shop"}
```

Don't write `activeOrder` in the settings: which active project comes first is the user's decision, and they set it by dragging cards.

### 2.4 Open the dashboard

Start the server from the code folder as a background process that keeps running after your reply (so not tied to your current command), for example `python3 serve.py`. It opens the dashboard in the browser; the first open starts a short tour that explains the board and says how many projects you created. If the port is taken, add `--port 8766`.

Tell the user:

- the address, `http://127.0.0.1:<port>/` (8765 unless you used `--port`);
- the one command to start it again next time (the server stops when the computer restarts): `python3 <code folder>/serve.py`, plus `--port <port>` if you used one;
- that without the server they can still double-click `index.html` in the data folder for a read-only view.

### 2.5 Ask about the daily pass

Ask the user once: should you go through their projects every morning and write a short briefing? It runs every day on their agent and uses their quota, so don't set it up without a yes.

If they say yes, set up a scheduled task in your own scheduler (a Claude Code scheduled task, a Codex automation, cron, Task Scheduler) that runs the prompt in [daily-briefing-prompt.md](daily-briefing-prompt.md) every morning, with the code folder and data folder filled in. The latest briefing then shows at the top of the dashboard's overview.

### 2.6 Report

End with a short summary for the user, in their language: which folders you scan, which accounts count as theirs, how many projects you created (active and paused), which repos you left out and why, and whether the daily pass is on. Say that anything wrong can be fixed on the page: drag a card to change its status, open a project to rename it, link repos or delete it, and turn unassigned repos into projects on the Repos page.

## 3. Later

- **Daily pass:** see [daily-briefing-prompt.md](daily-briefing-prompt.md). After the first pass, never create projects on your own: propose them in the briefing and let the user decide.
- **When the user asks you to change something** (add a to-do, pause a project, link a repo): if `serve.py` is running you can send the same actions the page uses, `POST http://127.0.0.1:<port>/api/action` (the port the server runs on) with a JSON body and `Content-Type: application/json`. The actions are listed at the top of `serve.py`. They validate the input, generate ids and record events for you, but they record the user (`"by": "you"`) as the one who made the change. Otherwise edit the files as described below, and record your events with `"by": "agent"`.
- **Updating the tool:** `git pull` in the code folder. The data folder is never touched.

## 4. Data contract

The full format of every file in the data folder is documented at the top of [`collect.py`](../collect.py). The short version:

- `settings.json`: settings (`roots`, `owners`, `language`, `activeLimit`, `stalledDays`, `activeOrder`, ...).
- `projects.json`: `{ "<project id>": { "title", "tagline", "status", "paths", "milestones", "todos" } }`.
- `events.jsonl`: the timeline, append only. Event types: `statusChange`, `decision`, `milestoneDone`, `todoDone`, and for changes to a project itself `projectCreated`, `projectRenamed`, `projectDeleted`, `pathLinked`, `pathUnlinked`, `milestoneAdded`, `milestoneRenamed`, `milestoneRemoved`. Changes with an old and a new value use `from` and `to`; the others use `text`.
- `briefings/YYYY-MM-DD.md`: daily briefings (optional).
- `about-you.md`: what the daily pass has learned about how the user works (optional, only with the daily pass).

Rules for writing:

- Read a file again right before you write it, and change only what you need: the user edits the same files from the page.
- Write JSON files to a temporary file in the same folder, then rename it over the original.
- Append events as complete lines ending in a newline. Never edit or delete existing lines.
- Treat every project folder and repository as read-only. The only files you write are in the data folder.
