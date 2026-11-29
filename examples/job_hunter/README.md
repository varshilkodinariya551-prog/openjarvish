# Job Hunter

Finds jobs that match your resume and applies to them for you, using a
**local** model (Ollama), so your resume never leaves your machine.

```
fetch jobs ─► pre-filter ─► AI score vs resume ─► cover letter ─► fill + submit
(Greenhouse,   (title,        (0-100, local       (tailored,       (Playwright,
 Lever,         location,      Ollama model)       facts only)      Greenhouse
 RemoteOK,      excludes)                                           and Lever)
 Remotive,
 Adzuna)
```

## Safety first

| Guardrail | Default |
|---|---|
| `auto_submit` | **false**: forms are filled and screenshotted, never submitted, until you flip it |
| `min_score` | 75: weaker matches are never applied to |
| `max_per_day` | 10 real submissions |
| `max_per_company_per_month` | 2 |
| Duplicates | never applies to the same posting twice, even if cross-posted |
| Unknown required question | **stops** and queues the job for you; nothing is guessed |
| CAPTCHA | stops and queues the job for you |
| Diversity (EEO) questions | always answered "decline to self-identify" |

LinkedIn and Indeed are deliberately not supported: automating them breaks
their terms and gets accounts banned.

## Setup

Requires Python 3.11+.

```bash
# 1. Install OpenJarvis (or just: pip install httpx pypdf playwright)
cd OpenJarvis && uv sync
uv pip install pypdf python-docx playwright
playwright install chromium

# 2. Local model
brew install ollama && ollama serve &   # macOS; see ollama.com for others
ollama pull qwen3:8b

# 3. Config
python examples/job_hunter/job_hunter.py init
#   edit ~/.openjarvis/job_hunter/config.toml:
#   [profile] name, email, phone, resume_path
#   [search]  title_keywords, exclude_title, locations
#   [answers] work authorisation, sponsorship, notice period...

# 4. Verify
python examples/job_hunter/job_hunter.py check
```

## Use it

```bash
# First run: score only, then read the matches and letters
python examples/job_hunter/job_hunter.py run --no-apply
python examples/job_hunter/job_hunter.py status

# Dry run: fills real forms in a visible browser, takes screenshots, submits nothing
python examples/job_hunter/job_hunter.py run
open ~/.openjarvis/job_hunter/screenshots

# Happy with the screenshots? Set  auto_submit = true  in the config, then:
python examples/job_hunter/job_hunter.py run

# Jobs that need a human (CAPTCHA, unanswerable question, non-Greenhouse/Lever link)
python examples/job_hunter/job_hunter.py review
python examples/job_hunter/job_hunter.py mark <key> applied
```

### Run it every morning

`crontab -e`, then add a line like:

```
0 9 * * 1-5  cd ~/OpenJarvis && .venv/bin/python examples/job_hunter/job_hunter.py run >> ~/.openjarvis/job_hunter/run.log 2>&1
```

Set `headless = true` for unattended runs.

## Where things live

`~/.openjarvis/job_hunter/`

- `config.toml` your settings
- `jobs.db` every job seen, its score, reason and status
- `letters/` generated cover letters
- `screenshots/` the form as filled (or the error), for every attempt

## Adding companies

- **Greenhouse:** on a company's careers page, open a job and look for
  `greenhouse.io/<token>/jobs/...` or `?gh_jid=`. Add `<token>` to `greenhouse_boards`.
- **Lever:** look for `jobs.lever.co/<slug>/...` and add `<slug>` to `lever_companies`.

A wrong token is just reported as "skipped" in the run output.

## Limits to know

- **Lever forms use hCaptcha.** When it shows a challenge, the job goes to `review`.
- **Remote boards and Adzuna** usually link to their own pages, not a Greenhouse or
  Lever form. Those jobs get a cover letter and land in `review` for you to apply.
- **Custom questions.** The model answers a required question only when your resume
  clearly covers it. Otherwise the job waits for you. Add common ones to `[answers]`.
- **Adzuna** only returns a snippet of each description, so its scores are rougher.

## Tests

```bash
pytest examples/job_hunter/test_job_hunter.py   # offline: no network, model, or browser
```
