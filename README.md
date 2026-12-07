# 项目全景

一个放在本机的项目看板：扫描你电脑上的 git 仓库，把每个项目的进度、卡点、待办和提交活动画成一页清爽的网页。数字从 git 现读，判断（进度到哪了、卡在哪、谁该办什么）由你或 Claude 写在一个 JSON 文件里。

A local dashboard for all the git projects on your machine: progress, blockers, to-dos and commit activity in one page. No server, no dependencies, one Python script and one HTML template. The UI is in Chinese.

![演示截图](docs/demo.png)

## 有什么

- **三页**，用底部 dock 切换：总览、项目、仓库。
- **图表**：近 30 天提交的堆叠柱状图、里程碑进度圆环、待办分工条、没提交文件的横条图。
- **可以自己排版**：拖模块标题换位置，拖右下角改尺寸，双击右下角恢复自动高度。布局存在浏览器里。
- **克制的动效**：切页浮现、数字滚动、图表生长；系统开了“减少动态效果”时全部关闭。
- **每日简报**：一段给 Claude Code 定时任务用的提示词，每天早上更新判断、刷新网页、写一份简报。见 [docs/daily-briefing-prompt.md](docs/daily-briefing-prompt.md)。
- 浅色和深色跟随系统。

## 先看演示

需要 Python 3.9 以上和 git，不用装任何包。

```bash
python3 collect.py --demo
```

然后用浏览器打开生成的 `demo.html`。演示用的是编出来的仓库数据，不会读你的仓库。

## 用在自己的项目上

1. 复制示例配置：

   ```bash
   cp notes.example.json notes.json
   ```

2. 编辑 `notes.json`：
   - `roots`：要扫描的文件夹。脚本会往下找两层 git 仓库（`collect.py` 里的 `DEPTH`），git worktree 也算；跳过 `node_modules` 这类文件夹。
   - `owners`：算作你自己的 GitHub 账号（可以加上同事的）。`origin` 属于其他账号的仓库会被当成下载来参考的，单独列在“仓库”页的“别人的仓库”里，不计入提交图和概览数字。没有远端的仓库算你的。留空就全部算你的。
   - `projects`：你想重点跟踪的项目，键是仓库的文件夹名。每个项目可以写阶段、里程碑、卡点和待办。待办的 `who` 填“你”或“Claude”。
   - `focus`：现在最该做的几件事。
3. 生成网页：

   ```bash
   python3 collect.py
   ```

4. 用浏览器打开 `index.html`。

不在 `projects` 里的仓库也会出现在“仓库”页的表格里，只是没有进度卡片。

`notes.json`、`index.html` 和 `简报/` 都在 `.gitignore` 里，你的项目信息不会进仓库。

## 让 Claude 每天更新

`notes.json` 手写也行，但它本来是给 agent 维护的：把 [docs/daily-briefing-prompt.md](docs/daily-briefing-prompt.md) 里的提示词设成 Claude Code 的定时任务，它每天会查看各仓库的变化，更新 `notes.json`，重新生成网页，并写一份简报。

## 文件

| 文件 | 作用 |
|---|---|
| `collect.py` | 扫描仓库，把数据填进模板 |
| `template.html` | 看板网页的全部界面代码，改样式改这里 |
| `notes.example.json` | 配置和判断的示例 |
| `test_collect.py` | 扫描规则的测试：`python -m unittest test_collect` |
| `docs/daily-briefing-prompt.md` | 每日简报的提示词 |

`index.html` 是生成出来的，不要直接改。

## 已知的限制

- 只往 `roots` 下找两层；找到仓库后不再往仓库里面找（子模块不会单独列出）。
- 同一个仓库的几个 worktree 会各占一行，但近 30 天的提交只算在第一个上，免得重复计算。
- “没推送的提交”数的是当前分支上、任何远端都没有的提交；没有远端的仓库显示“无远端”。
- 自己 fork 的仓库 `origin` 是你的账号，会算成你的。
- 布局存在浏览器的 localStorage 里，换浏览器或清数据后会恢复默认。
- 界面只有中文。

## 许可

MIT
