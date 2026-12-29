# Security

## Reporting a vulnerability

**Please do not open a public issue.** Use the
[private report form](https://github.com/emanueledemarchis/Orkuzio/security/advisories/new) on GitHub, or write to
[info@orkuzio.com](mailto:info@orkuzio.com). Only the maintainer reads them.

Include, if you can:

- the version (Settings → Updates) and how you installed it (Docker, desktop app, from the code);
- what an attacker could do, and what they need to do it;
- the steps to reproduce it.

Remove API keys, tokens and personal data from logs and screenshots.

ORKUZIO is maintained by one person, so there are no guaranteed response times. You will get an answer where you wrote. Once a fix is
published, the problem is described publicly and you are credited, if you want to be. Please wait for the fix before talking about it in
public.

## Supported versions

Only the [latest version](https://github.com/emanueledemarchis/Orkuzio/releases/latest) receives security fixes. ORKUZIO tells you when a new
one is out, and you can update with one click or with `orkuzio update`.

## What is particularly interesting

- Escaping from the command sandbox, or from a workspace folder.
- Content from a *local-only* workspace reaching a remote model or service.
- Changing files, running commands or performing external actions without the required approval, also through prompt injection.
- Getting in from the network without the password, or bypassing the token of MCP clients and hosts.
- Reading saved keys and tokens.
- Tampering with updates.

## Known and intended

These are documented choices, not vulnerabilities:

- With the sandbox on, the Docker installation gives the backend access to Docker, which is equivalent to administering the computer.
  `./install.sh --no-sandbox` avoids it.
- Local MCP servers that you connect run with your permissions.
- The backup contains the keys that decrypt your secrets: keep it safe.
- The desktop packages are not signed yet.

A model that gives a wrong or unpleasant answer is not a vulnerability; one that gets around a protection is.

How ORKUZIO protects your data is described in the
[technical documentation](docs/DOCUMENTATION.md#9-security-and-privacy).

Problems in Ollama, Docker, PostgreSQL, Qdrant or ComfyUI should be reported to their own projects.
