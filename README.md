# Habib Dashboard

A board of jobs, internships, PhDs and master's programmes, with deadlines and fit scores.

- `site/` is the website. `site/jobs.json` holds the listings.
- `scripts/update.py` looks for new jobs every morning and scores them.
- `config.json` holds the keywords and limits used for scoring. Edit it to change what the board looks for: `interests` lists the topics, `max_years` is the most experience a job may ask for, and `technical_finance_titles` lists jobs to leave out.
- `.github/workflows/update.yml` runs the update at 7:20 am Pakistan time and publishes the site.

## Turn it on
1. Settings > Pages > Source: choose **GitHub Actions**.
2. Actions > Update and publish jobs > **Run workflow**.
3. Optional: ask for a ReliefWeb app name (https://apidoc.reliefweb.int/). Then go to Settings > Secrets and variables > Actions > Variables and add `RELIEFWEB_APPNAME`.

This repository is public. Do not add a resume, phone number, email or password to it.
