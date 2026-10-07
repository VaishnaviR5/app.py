# Abstract Finder (Streamlit app)

Upload an Excel or CSV list of studies. For every study with a missing abstract, the app searches
**PubMed, Europe PMC, OpenAlex, Semantic Scholar and Crossref** (plus ClinicalTrials.gov and the
journal's own page), fills in the exact abstract, and records where it came from, or why it could
not be found. You download a new Excel file; the original is not changed.

## Files

| File | What it is |
|---|---|
| `app.py` | The web page (upload, settings, progress bar, download) |
| `finder.py` | The search engine (same logic as the Colab script) |
| `requirements.txt` | Python packages the app needs |

## Run it on your own computer

1. Install Python 3.10 or newer.
2. In a terminal, inside this folder:
   ```
   pip install -r requirements.txt
   streamlit run app.py
   ```
3. Your browser opens at http://localhost:8501.

## Put it online for free (Streamlit Community Cloud)

1. Create a free account at https://github.com and make a new repository (for example `abstract-finder`).
2. Upload the three files `app.py`, `finder.py` and `requirements.txt` to the repository.
3. Go to https://share.streamlit.io and sign in with your GitHub account.
4. Click **Create app** → **Deploy a public app from GitHub**, choose your repository,
   branch `main`, main file `app.py`, then **Deploy**.
5. After a few minutes you get a public link (e.g. `https://abstract-finder.streamlit.app`).
   Anyone with the link can use it.

## Limits to know

- **Keep the tab open** while it runs. Closing the tab stops the job.
- Speed: about 2–5 seconds per study that needs searching.
- On the free hosting, the app **goes to sleep** after a period of no use; the first visitor then waits about a minute for it to wake up.
- All users share one server, so databases may slow it down if many people run large files at the same time.
- Journal websites that forbid tools, or show robot checks, are skipped on purpose. Those studies are listed in
  the **Check manually** sheet with a link.
