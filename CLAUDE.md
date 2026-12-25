# Walk challenge bot — notes for Claude

This is a PUBLIC repository. Never commit names of participants, phone numbers, card numbers, keys or chat contents.

- Telethon userbot plus a scheduled GitHub Actions pass (`.github/workflows/challenge.yml`, `gh_run.py once`). The code was moved here on 2026-12-25 from the private repo kardiolog08/mashhur-ai-agency (`challenge/`), because the private repo ran out of free Actions minutes. The detailed history and the doctor's decisions are in that repo's `challenge/CLAUDE.md`.
- State (SQLite DB, Telegram session, `secrets.json`, logs, `cms.key`) is kept only encrypted: the Actions cache holds `state.enc`, AES-256 with repo secret `CHALLENGE_KEY`.
- Private lists (pauses, people not asked for the book, coach-only people) live in `private.enc` and are applied by `bot/people.py`. The plain copy is in the private repo: `challenge/private_people.json`.
  - To change them: edit that file, then `openssl cms -encrypt -binary -aes256 -outform PEM recipient.pem < private_people.json > private.enc` and commit `private.enc` here.
- Commands: commit `control.txt` encrypted the same way (`openssl cms -encrypt … recipient.pem`), with plain text such as `cmd: once`, `cmd: monthly-test` or a login step. Afterwards delete `control.txt` in a second commit.
- Logs are public, so `gh_run.py` hides participant names in printed lines and writes detailed logs only to the encrypted `data/logs/`.
- After editing code, run `python challenge.py selftest`.
