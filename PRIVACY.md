# Privacy Policy — Personal OS

_Last updated: 13 September 2026_

Personal OS is a **single-user application that runs entirely on one person's own
computer**. It is not a hosted service, it has no users other than the person who
installed it, and it has no servers of its own.

This document exists because some third-party APIs the app can connect to — WHOOP,
for example — require a privacy policy URL before issuing credentials. What follows
describes exactly what the software does.

## Who operates it

Each installation is operated by the individual who installed it, on their own
machine, under their own accounts and their own API credentials. There is no
central operator, no shared deployment, and no account system.

## What it stores, and where

Everything the app writes goes to the local filesystem, inside a folder the user
chooses (by default an Obsidian vault in their home directory):

- Learning progress, session transcripts, notes, and to-do items
- Data fetched from third-party APIs the user has explicitly connected
- OAuth tokens for those APIs, in a local JSON file

Nothing is uploaded anywhere. There is no analytics, no telemetry, no crash
reporting, and no usage tracking of any kind. The app makes no outbound network
requests except to the services listed below, and only to read the user's own data.

## Third-party services

The app can connect to these on the user's instruction. Each is optional, and the
app runs without any of them.

| Service | What is read | Direction |
|---|---|---|
| **WHOOP** | The user's own workouts, recovery, sleep and cycles | Read-only, inbound |
| **chess.com** | The user's own public game archives | Read-only, inbound, unauthenticated |
| **Anki** (local) | The user's own flashcard collection, on the same machine | Local only |
| **Anthropic (Claude)** | Prompts the user sends, via the Claude CLI | Outbound, user-initiated |

Data retrieved from these services is written to the user's own disk and used only
to display it back to them. It is never forwarded, aggregated, sold, or shared.

## WHOOP specifically

The app requests read-only scopes (`read:profile`, `read:workout`, `read:recovery`,
`read:sleep`, `read:cycles`, `read:body_measurement`) plus `offline` so it can refresh
its own access token. It never writes to WHOOP.

Tokens are stored in a JSON file on the user's machine. Access can be revoked at any
time from the user's WHOOP account settings, and deleting that file disconnects the
integration immediately.

## Retention and deletion

Data persists until the user deletes it. Because everything is a plain file on their
own disk, deletion is deleting the file or the folder. There is nothing to request
and no one to request it from.

## Children

The app is not directed at children and collects nothing from anyone other than the
person who installed and operates it.

## Changes

Material changes will be reflected in this file, whose history is public in this
repository.

## Contact

Questions about this policy: open an issue on
<https://github.com/adamkim1006/personal-os>.
