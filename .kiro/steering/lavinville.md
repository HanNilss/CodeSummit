---
inclusion: fileMatch
fileMatchPattern: 'lavinville/**'
---

# Lavinville — team rules for AI assistants

The Lavinville avalanche-safety demo lives in `lavinville/`. Three people, each with
their own Kiro, build it in parallel. Read `lavinville/contract.md` and
`lavinville/TASKS.md` before changing anything in `lavinville/`.

## Ownership — edit only your owner's files
| Owner | Files |
|-------|-------|
| Person 1 — central / safety logic | `lavinville/central.py` |
| Person 2 — skiers / world | `lavinville/resort.py`, `lavinville/phones.py` |
| Person 3 — graphical profile | `lavinville/templates/`, `lavinville/static/` |
| Shared — change only by team agreement | `lavinville/mqttutil.py`, `lavinville/contract.md` |

- Ask your human which role they own, and edit only those files.
- Treat `mqttutil.py` and `contract.md` as **read-only** unless the team agrees to a change.
  If you need a new topic or template variable, propose the edit to your human first.
- Need something from another owner's file? Don't edit it: add a line to
  `lavinville/TASKS.md` and tell your human.

## The contract is the glue
- Services talk ONLY through LavinMQ (MQTT, `localhost:1883`, guest/guest). Never import
  one service into another.
- Use the topic constants and helpers in `mqttutil.py`; never hard-code topic strings.
- Routes pass exactly the template variables listed in `contract.md`; templates rely on
  those names. Keep both sides in sync via the contract.

## Git (everyone pushes to main, no branches)
- `git pull --rebase` before starting and before pushing (repo is `pull.rebase=true`).
- Commit small and scoped: `lavinville: <what>` or `<file>: <what>`. Tick your TASKS.md line
  in the same commit.
- Never commit `.env` or `.venv/`. Never force-push.
- A conflict in a shared file (`mqttutil.py`, `contract.md`) → stop and ask your human.

## Running
- Broker: `../../start.sh` from `lavinville/` (local LavinMQ, no Docker).
- Venv: `/home/henrique/LavinMQ/.venv` (has paho-mqtt); `pip install -r requirements.txt`.
- Run each program from the `lavinville/` folder: `python central.py` (:8000),
  `python resort.py`, `python phones.py` (:8001).
