# Security

Hermes Organizer can rename and move files, but only after a person approves each change. A bug that skips that approval, writes outside the scanned folder, leaks a key, or deletes a file is a security issue.

## What to report

Please report:

- a path that changes a file without a matching approval
- a way to reuse or forge an approval
- a key, token, or credential written to a log, error, or repository file
- a scan or write that leaves the folder the user named
- any delete of a user file

## How to report

Use GitHub's private vulnerability reporting on this repository:

1. Open the **Security** tab.
2. Choose **Report a vulnerability**.

If that form is not available, open a GitHub issue that asks for a private contact and does not include exploit details, keys, or personal files.

Please do not file a public issue that includes a working exploit, a real key, or someone else's files.

## What not to send

- API keys, OAuth tokens, or `.env` files
- real Drive files, scan reports, or execution logs
- personal names, emails, or local machine paths that are not needed to reproduce the bug
