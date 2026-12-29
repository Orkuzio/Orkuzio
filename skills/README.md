# Skills

Reusable procedures that specialists can turn on. A skill is a Markdown file: a header between `---` with the metadata and,
below it, the instructions the agent receives.

```
---
id: code-review            # unique, used by specialists
name: Code review
version: 1                 # raise it at every substantial change
description: One line on what it does and when to use it.
tools: [read_file, search] # tools it needs (they must be in the base profile)
stacks: []                 # empty = any stack
triggers: [review, rivedi] # words that activate it; empty = always
---
Instructions…
```

For each assignment (a chat message, a task at the table) the prompt includes only the specialist's enabled skills whose
`triggers` appear in the request (as the start of a word: "test" also matches "testing") and whose `tools` the specialist
really has. The others stay out, because instructions that are not needed only make the prompt longer.

Versions are those in git: the action log records `id@version` and the file's commit.
