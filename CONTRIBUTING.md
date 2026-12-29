# Contributing to ORKUZIO

Thank you for wanting to help. ORKUZIO is maintained by one person, so small, focused contributions are the easiest to
review and accept.

## Where to write

| You want to | Go to |
|---|---|
| Ask a question or share an idea | [Discussions](https://github.com/emanueledemarchis/Orkuzio/discussions) |
| Report something that does not work | [New issue](https://github.com/emanueledemarchis/Orkuzio/issues/new/choose) |
| Report a security problem | In private: see [SECURITY.md](SECURITY.md) |
| See what is planned | [ROADMAP.md](ROADMAP.md) |

You can write in English or Italian. Everyone is expected to follow the [code of conduct](CODE_OF_CONDUCT.md).

## Before you start

- **Small fixes** (a bug, a typo, a translation): open a pull request directly.
- **New features or larger changes:** open an issue or a discussion first, so you do not spend time on something that does not
  fit.
- Issues labelled
  [good first issue](https://github.com/emanueledemarchis/Orkuzio/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22)
  are a good place to begin.

## Setting up

Requirements and commands are in the [README](README.md#working-on-the-code). The
[technical documentation](docs/DOCUMENTATION.md) explains the architecture, and the [runtime map](docs/RUNTIME_MAP.md) how an
agent runs.

## Making a change

1. Fork the repository and create a branch from `main`.
2. Keep to one topic per pull request.
3. Add a test. For a bug, the test should fail without your fix. If the change touches an interface flow, add one in
   `frontend/e2e/`.
4. Update the documentation if behaviour changes, and [CHANGELOG.md](CHANGELOG.md) if users will notice.
5. Run the checks:

   ```bash
   make check          # lint, types and tests for backend and frontend
   make e2e-pulito     # interface tests, on a separate copy with its own data
   ```

6. Open the pull request, saying what changes, why, and how you tried it.

**Changes made with AI tools** are welcome. You are responsible for them: read, understand and test the code before sending it.

## Conventions

- **Existing code** has comments and commit messages in Italian. Yours can be in English.
- **Interface texts** are written in Italian inside `tr("…")`, with the English in `frontend/src/i18n/en.json` (server messages in
  `server.en.json`). The checks report missing translations. If you do not speak Italian, say so in the pull request and the
  Italian text will be added for you.
- **Database changes** need an Alembic migration.
- **Protections stay on.** A change must not weaken the approval of changes, the sandbox, local-only workspaces or the action log.
- **New dependencies** need a reason and a license compatible with Apache 2.0.

More details in the [technical documentation](docs/DOCUMENTATION.md#11-development).

## License of contributions

By sending a contribution you agree that it is distributed under the project's licenses: [Apache 2.0](LICENSE) for code and
[CC BY 4.0](docs/LICENSE.md) for documentation. The ORKUZIO name, logo and mascot follow [TRADEMARKS.md](TRADEMARKS.md).
