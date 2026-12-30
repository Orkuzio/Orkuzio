# Changelog

What changes for people who use ORKUZIO. Each version published on GitHub takes its notes from here.

## Unreleased

- When Ollama cannot load a local model, Auto skips it for two minutes if another model is available.
  The chat and the Auto ladder show why.

## 0.4.2

- The work table answers in the language of your request: plan, agents' answers and summary. Before, an
  English request could get Italian answers.
- More of the work table is translated in the English interface: the proposed plan, the automatic checks
  and the agents' handoffs.
- A review is no longer marked as contradicted when a narrower test run fails first and then the whole
  suite passes.

## 0.4.1

- Local models get more edits right: ORKUZIO restores the indentation and line breaks they lose, removes
  the `+` signs copied from a diff and no longer leaves duplicated lines.
- All drop-down menus now have the same look, in the chat, the settings and the work table.
- New benchmark of local models on a real project, with advice on which one to use.

## 0.4.0

- Updates from inside the app: ORKUZIO tells you when a new version is out, shows what changed and
  installs it with one click. The Docker installation updates with `orkuzio update`.
- A copy of your data is saved before every update.
- With no models available, ORKUZIO recommends one that suits your computer and opens the setup guide.
- Servers and hosts tell you when their versions no longer work together.
- New faces for the agents.
