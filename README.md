# job-radar

Finds job posts, scores them against your profile, and sends you the good ones with a direct link.
It runs on your own machine, costs nothing to run, and never applies for you.

**Sources:** LinkedIn job alert emails (IMAP), links you add yourself, and the public Greenhouse, Lever and Ashby job boards.
**Scoring:** Ollama on your machine by default, Anthropic if you set a key, and a built-in local scorer when neither answers.
**Output:** Telegram alerts at 80 and above, a daily digest at 60 and above, and a command line review queue.

## Setup

You need Python 3.11 or newer.

```bash
make install            # creates .venv and .env
source .venv/bin/activate
jobradar doctor         # shows what is set up and tests the LLM
```

Everything in `.env` is optional. Fill in what you want to use.

| What | How |
|---|---|
| **Ollama** | Install from [ollama.com](https://ollama.com), then `ollama pull llama3.1:8b` |
| **Telegram** | Create a bot with [@BotFather](https://t.me/BotFather), set `TELEGRAM_BOT_TOKEN`, send your bot a message, run `jobradar telegram-chat-id`, set `TELEGRAM_CHAT_ID` |
| **LinkedIn emails** | Create job alerts on LinkedIn with email delivery. Set `IMAP_USER` and `IMAP_PASSWORD`. Gmail needs an [app password](https://myaccount.google.com/apppasswords) |
| **Email fallback** | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_TO`. Used when Telegram is off or fails |
| **Your CV** | `jobradar profile your-cv.pdf` reads it once with the LLM and saves the facts in `profile.json` (gitignored). Check the file, you can edit it |
| **Anthropic** | `ANTHROPIC_API_KEY`. Paid per use. Job texts and your profile are then sent to Anthropic |

Edit your languages, preferences, target roles, score caps and companies in `config.yaml`. After a change, run
`jobradar rescore --all`.

## Daily use

```bash
jobradar run-once                     # check all sources, score, send alerts
jobradar list --min-score 60          # add --min-chance 35 for jobs worth applying to
jobradar show 7d9be58b                # the first characters of the id are enough
jobradar mark 7d9be58b shortlisted    # or skipped, applied, new
jobradar digest                       # send and print. --dry-run only prints, --all repeats old jobs
jobradar draft 7d9be58b               # cover letter, at most 120 words, saved in drafts/
jobradar add <url>
jobradar rescore                      # score again what the LLM missed. --all after a profile change
```

Drafts use `cv.md` if you add one (gitignored), otherwise `profile.json`, otherwise the profile in `config.yaml`.

The first run finds many jobs at once. Each run sends at most 40 to the LLM (`llm.max_jobs_per_run`), best titles first, and
the rest wait for the next run.

### LinkedIn jobs and full descriptions

Alert emails contain only title, company and location, and job-radar does not open LinkedIn pages. Those jobs are scored on
that alone. When one looks good, copy its description and add it:

```bash
jobradar add https://www.linkedin.com/jobs/view/123 --text-file -    # paste, then Ctrl+D
```

Or drop a `.txt` or `.md` file in `inbox/`. It is picked up on the next run:

```
title: Technical Program Manager
company: Acme
location: Remote, EU
https://www.linkedin.com/jobs/view/123

Paste the description here...
```

A file with several links, one per line, adds each of them. `.url` shortcuts work too.

## Check that it works

```bash
jobradar test-alert                    # one Telegram or email message
jobradar parse-email alert.eml         # what the parser reads from a saved LinkedIn alert, stores nothing
jobradar rescore --min-score 80        # score the top 35 again and compare local, before and now
```

To save an alert in Gmail: open it, choose the three dots, then "Download message". A saved `.eml` in `inbox/` is also
picked up by `run-once`.

## Add companies

Open the company's careers page, click a job and look at the address. The slug is the part after the host:

| Address | Entry in `config.yaml` |
|---|---|
| `job-boards.greenhouse.io/`**gitlab**`/jobs/...` | `{name: "GitLab", ats: greenhouse, slug: "gitlab"}` |
| `jobs.lever.co/`**pigment**`/...` | `{name: "Pigment", ats: lever, slug: "pigment"}` |
| `jobs.eu.lever.co/`**acme**`/...` | `{name: "Acme", ats: lever-eu, slug: "acme"}` |
| `jobs.ashbyhq.com/`**n8n**`/...` | `{name: "n8n", ats: ashby, slug: "n8n"}` |

`ats: unknown` keeps a company in the list without checking it.

## Schedule

**cron** (`crontab -e`, with your own path). Times are the machine's local time:

```cron
*/30 * * * * cd /home/you/job-radar && .venv/bin/jobradar run-once >/dev/null 2>&1
0 8 * * *    cd /home/you/job-radar && .venv/bin/jobradar digest >/dev/null 2>&1
```

**Or keep one process running:** `jobradar serve` uses `schedule` and `timezone` from `config.yaml`. Use one of the two, not both.

Problems are in `logs/jobradar.log`, and per source in the `runs` table of `data/jobradar.db`.

## Applying

job-radar never applies for you. For each job that passes your cutoff:

1. `jobradar show <id>` for the link, the gaps and the suggested angle.
2. `jobradar draft <id>` for a cover letter. Edit it.
3. Open the link and submit the company's form yourself. LinkedIn jobs: apply on LinkedIn or, if linked, on the company site.
4. `jobradar mark <id> applied`, or `skipped`.

## How scoring works

1. Jobs whose title is far from your target roles, or that hit a cap below your digest score, get a local score and skip the LLM.
2. The rest go to the LLM, two at a time. The answer must be valid JSON in the expected shape. A bad answer is retried once,
   then the local scorer takes over.
3. The caps under `blockers` in `config.yaml` (German fluency, US only, frequent on-site and so on) are applied in code after that,
   so the model cannot talk its way past them.

**Office days:** remote is best, and up to about 2 office days a month is fine (`max_office_days_per_month`). Weekly presence is
capped at 55 in the EU and is a hard blocker outside it. When a posting does not say how often, the local scorer answers
"maybe" with 69 at most, and the job shows up in the digest with that note.

**Interview chance** is the LLM's estimate, in percent, that a cold application gets a first interview. Jobs under
`thresholds.min_interview_chance` (35) are left out of alerts and the digest, and stay visible in `jobradar list`. It is a
judgment, not a statistic. The local scorer cannot estimate it, so without an LLM jobs show "not estimated" and are not cut.

**Salary** never affects the score.

The prompt is in `src/jobradar/prompts/scoring.txt`. Roles, preferences and caps are filled in from `config.yaml`. To use your own, set `llm.scoring_prompt_file`.

A job is stored once per address, and once per company, title and location. A changed description is scored again but never
alerts twice. A role listed once per country gives one alert.

## Safety

- **Link only.** Nothing is ever submitted for you. Auto-apply is out of scope.
- **No LinkedIn login.** No LinkedIn password is asked for or stored, and no LinkedIn session is automated.
- **Secrets stay in `.env`**, which is gitignored, and they are removed from logs. If one leaks, revoke the Telegram token
  with @BotFather and delete the app password in your Google account.
- **Polite fetching.** Two seconds between requests to one host, backoff on 429, 403 and server errors, cached pages, and
  robots.txt is respected.
- The mailbox is opened read-only, so messages stay unread.

## Optional browser modules

Both are off by default and need `pip install -e ".[browser]" && playwright install chromium`.

- `ENABLE_PUBLIC_SCRAPE=true` loads public job pages in a signed-out headless browser when a normal request gives too little
  text. It also lifts the block on LinkedIn pages. **LinkedIn's terms restrict automation**, and its robots.txt does not allow
  general bots, so with `http.respect_robots: true` those pages are still skipped.
- `ENABLE_BROWSER_PREFILL=true` allows `jobradar prefill <id>`. It opens the job in the browser profile set in
  `BROWSER_PROFILE_DIR`, fills in name, email and phone, prints `HUMAN CONFIRM REQUIRED` and stops. It never clicks anything
  and refuses LinkedIn pages. Close that browser first, and use a separate profile folder: recent Chrome versions do not allow
  automation of the default one.

## Development

```bash
make test
make lint
```

To add a source, implement `fetch()` and `commit()` as in `src/jobradar/sources/` and return it from `build_sources()`.
