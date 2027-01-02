# Habib Dashboard

A board of jobs, internships, PhDs and master's programmes, with deadlines and fit scores.

- `site/` is the website. `site/jobs.json` holds the listings.
- `scripts/sources.py` reads the job sites, and `scripts/update.py` checks, scores and saves what they return.
- `config.json` holds the keywords and limits used for scoring. Edit it to change what the board looks for: `interests` lists the topics, `max_years` is the most experience a job may ask for (`max_years_international` for jobs abroad), `international_organisations` and `known_pakistani_organisations` list the employers that are trusted, and `technical_finance_titles` lists jobs to leave out. For government jobs, `my_degrees` and `domicile_ok` decide which posts fit.
- `.github/workflows/update.yml` runs the update every day, usually by 8:30 am Pakistan time, and publishes the site.

## Turn it on
1. Settings > Pages > Source: choose **GitHub Actions**.
2. Actions > Update and publish jobs > **Run workflow**.

This repository is public. Do not add a resume, phone number, email or password to it.
