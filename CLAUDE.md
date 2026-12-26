# Walk challenge bot — notes for Claude

This is a PUBLIC repository. Never commit names of participants, phone numbers, card numbers, keys or chat contents.

- Telethon userbot plus a scheduled GitHub Actions pass (`.github/workflows/challenge.yml`, `gh_run.py once`). The code was moved here on 2026-12-25 from the private repo kardiolog08/mashhur-ai-agency (`challenge/`), because the private repo ran out of free Actions minutes. The detailed history and the doctor's decisions are in that repo's `challenge/CLAUDE.md`.
- State (SQLite DB, Telegram session, `secrets.json`, logs, `cms.key`) is kept only encrypted: the Actions cache holds `state.enc`, AES-256 with repo secret `CHALLENGE_KEY`.
- Private lists (pauses, people not asked for the book, coach-only people) live in `private.enc` and are applied by `bot/people.py`. The plain copy is in the private repo: `challenge/private_people.json`.
  - To change them: edit that file, then `openssl cms -encrypt -binary -aes256 -outform PEM recipient.pem < private_people.json > private.enc` and commit `private.enc` here.
- Commands: commit `control.txt` encrypted the same way (`openssl cms -encrypt … recipient.pem`), with plain text such as `cmd: once`, `cmd: monthly-test` or a login step. Afterwards delete `control.txt` in a second commit.
- Logs are public, so `gh_run.py` hides participant names in printed lines and writes detailed logs only to the encrypted `data/logs/`.
- After editing code, run `python challenge.py selftest`.
- 2026-12-26 (doctor's request): staff. `staff.enc` (CMS, recipient.pem; tar.gz of staff.json + PDFs; plain copies only in the session scratchpad) holds staff names, phones, job-description PDFs, the 7-step reglament and the control texts.
  - `bot/staffdocs.py`: sends each job description once (v2 deleted the v1 copy for both sides), renames the contact, follows up replies (24 h reminder, 48 h note to the doctor). Meta `staff:<key>`.
  - `bot/staffctl.py`: from 2026-12-28 on workdays — morning checklist, 16:00+ evening report request, one reminder, replies stored in meta `ctl:<date>:<key>:rep`; reglament PDF once; Friday weekly ask; monthly asks on the 1st. The doctor wants ONLY a monthly report: on the 3rd, staff report + `reconcile_month` (Novamed conclusions per visit: new = paid, repeat ≤14 days after the previous visit = free, later = paid; site requests (bot sender or «сайт» words) merged with admin bookings by phone, one phone = one patient; vs «Qabul kardiolog» bookings vs the sales head's monthly numbers; the numbers go to the sales head ONLY after the doctor writes «Тасдиқ» in Saved Messages — `approved_send`). `bot/reconcile.py` is copied from the private repo's recall.py.
- 2026-12-26 (doctor's standing request): `bot/birthdays.py` greets Telegram contacts whose birthday is today (contacts.getBirthdays), card by gender from `assets/bday/`, once a year per person (meta `bday:<uid>:<year>`), 09–21, list to Saved Messages.
