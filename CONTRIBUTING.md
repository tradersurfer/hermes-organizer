# Contributing

Thanks for looking at Hermes Organizer. This is a small public project: scan a folder, propose names, and change files only after a person approves each one.

## Before you change anything

Read [docs/REVIEW_RULES.md](docs/REVIEW_RULES.md). Those rules come from the Hermes catalog review and apply to every change.

The short version:

- The agent proposes. A person decides.
- What is shown is what runs.
- Fail closed.
- Never delete a file.
- Do not lower the 0.60 confidence threshold.

## Setup

Python 3.11 to 3.14.

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt pytest pyyaml
```

Edit the core in `hermes_organizer/`, then refresh the plugin copy:

```bash
.venv/bin/python scripts/build_plugin_core.py
```

A test fails if the plugin copy is stale.

## Tests

```bash
.venv/bin/python -m pytest tests -q
```

Two tests skip on a fresh clone. They compare against private scan reports that stay off this repository.

## Pull requests

- Keep the change focused.
- Say what was true before, what is true after, and how you tested it.
- Do not bump the version in a pull request unless the maintainers asked for a release.
- Do not commit real Drive files, scan reports, execution logs, API keys, `.env` files, or internal agent handoff and review notes.

## Security

Report a vulnerability as described in [SECURITY.md](SECURITY.md). Do not open a public issue for a security problem.
