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

## Limits to know

- **Keep the tab open** while it runs. Closing the tab stops the job.
- Speed: about 2–5 seconds per study that needs searching.
- On the free hosting, the app **goes to sleep** after a period of no use; the first visitor then waits about a minute for it to wake up.
- All users share one server, so databases may slow it down if many people run large files at the same time.
- Journal websites that forbid tools, or show robot checks, are skipped on purpose. Those studies are listed in
  the **Check manually** sheet with a link.
