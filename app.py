"""
Abstract Finder - Streamlit app
Upload an Excel/CSV list of studies -> missing abstracts are filled from
PubMed, Europe PMC, OpenAlex, Semantic Scholar, Crossref (+ ClinicalTrials.gov
and journal web pages) -> download the completed Excel.
Run locally:   streamlit run app.py
"""
import io
import time

import pandas as pd
import streamlit as st

import finder

st.set_page_config(page_title="Abstract Finder", page_icon="📄", layout="centered")

# ---------------------------------------------------------------- header
st.title("📄 Abstract Finder")
st.write(
    "Upload your list of studies (Excel or CSV). For every study with a missing abstract, "
    "the app searches **PubMed, Europe PMC, OpenAlex, Semantic Scholar and Crossref** "
    "(plus ClinicalTrials.gov and the journal's own page), fills in the exact abstract, "
    "and tells you **where it came from** - or **why it could not be found**."
)
with st.expander("How it works and what it needs"):
    st.markdown(
        """
- **Only a Title column is required.** DOI, PMID, Author and Year columns make matching more precise.
- Search order for each paper: **PMID → DOI → title + first author + year → title only**.
- A paper found by search is only accepted if the **title is ≥ 88 % similar** and the author/year
  do not contradict it. Letters, comments and replies with the same title are skipped.
- Your original file is **not changed** - you download a new file.
- About **2–5 seconds per paper** that needs searching (≈ 10–20 min for 400 papers with ~125 missing).
  **Keep this tab open until it finishes.**
- Uploaded files are processed in memory only for this session and are not stored.
"""
    )

# ---------------------------------------------------------------- upload
up = st.file_uploader("1. Upload your file", type=["xlsx", "xls", "csv"])
if up is None:
    st.stop()

data = up.getvalue()
try:
    if up.name.lower().endswith(".csv"):
        sheet = None
        df_in = pd.read_csv(io.BytesIO(data))
    else:
        xls = pd.ExcelFile(io.BytesIO(data))
        sheet = st.selectbox("Sheet", xls.sheet_names) if len(xls.sheet_names) > 1 else xls.sheet_names[0]
        df_in = pd.read_excel(xls, sheet_name=sheet)
except Exception as e:
    st.error(f"Could not read the file: {e}")
    st.stop()

st.success(f"Loaded **{len(df_in)} studies** from *{up.name}*" + (f" (sheet: {sheet})" if sheet else ""))

# ---------------------------------------------------------------- columns
st.subheader("2. Check the columns")
st.caption("The app guessed which column holds what. Change any that are wrong; '(none)' means your file doesn't have it.")
guess = finder.detect_columns(df_in)
options = ["(none)"] + [str(c) for c in df_in.columns]
labels = {"title": "Title (required)", "abstract": "Abstract", "doi": "DOI", "pmid": "PMID",
          "author": "Author(s)", "year": "Year"}
cols = {}
c1, c2 = st.columns(2)
for n, key in enumerate(labels):
    default = str(guess[key]) if guess[key] is not None else "(none)"
    with (c1 if n % 2 == 0 else c2):
        choice = st.selectbox(labels[key], options, index=options.index(default), key=f"col_{key}")
    cols[key] = None if choice == "(none)" else df_in.columns[[str(c) for c in df_in.columns].index(choice)]

if cols["title"] is None:
    st.error("Please choose the Title column.")
    st.stop()

if cols["abstract"] is not None:
    has_abs = df_in[cols["abstract"]].apply(finder.looks_like_abstract)
    st.info(f"**{int(has_abs.sum())}** studies already have an abstract · "
            f"**{int((~has_abs).sum())}** are missing or look incomplete.")

# ---------------------------------------------------------------- settings
st.subheader("3. Settings")
email = st.text_input("Your email (optional - sent politely to the databases, makes them faster)",
                      placeholder="name@example.com")
with st.expander("More settings (optional)"):
    only_missing = st.checkbox("Only fill missing abstracts (untick to re-fetch ALL abstracts)", value=True)
    refetch_short = st.checkbox("Also re-check very short / cut-off abstracts", value=True)
    journal_pages = st.checkbox("Last step: try the journal's own web page (via DOI)", value=True)
    ncbi_key = st.text_input("NCBI API key (makes PubMed faster)", type="password")
    s2_key = st.text_input("Semantic Scholar API key (fewer 'did not respond')", type="password")

# ---------------------------------------------------------------- run
st.subheader("4. Find abstracts")
file_id = f"{up.name}-{len(data)}"
if st.session_state.get("file_id") != file_id:
    st.session_state.pop("result", None)
    st.session_state["file_id"] = file_id

if st.button("🔍 Find abstracts", type="primary", use_container_width=True):
    finder.configure(email=email, ncbi_key=ncbi_key, s2_key=s2_key, only_missing=only_missing,
                     refetch_short=refetch_short, journal_pages=journal_pages)
    bar = st.progress(0.0, text="Starting…")
    stats = st.empty()
    t0 = time.time()

    def progress(done, total, counts):
        el = time.time() - t0
        eta = el / done * (total - done) if done else 0
        bar.progress(done / total, text=f"{done} / {total} studies · about {int(eta // 60)} min "
                                         f"{int(eta % 60)} s left")
        stats.markdown(f"Already had abstract: **{counts['Already in file']}** · "
                       f"Found: **{counts['FOUND']}** · Not found: **{counts['NOT FOUND']}**")

    try:
        out = finder.run(df_in.copy(), cols=cols, progress=progress)
    except Exception as e:
        st.error(f"Something went wrong: {e}")
        st.stop()
    buf = io.BytesIO()
    finder.save(out, buf)
    st.session_state["result"] = {"df": out, "xlsx": buf.getvalue(),
                                  "minutes": round((time.time() - t0) / 60, 1)}
    bar.progress(1.0, text="Done ✅")

# ---------------------------------------------------------------- results
res = st.session_state.get("result")
if res:
    out = res["df"]
    status = out["Abstract status"].astype(str)
    found = status.str.startswith("FOUND")
    st.subheader("5. Results")
    a, b, c = st.columns(3)
    a.metric("Already had abstract", int((status == "Already in file").sum()))
    b.metric("Found now", int(found.sum()))
    c.metric("Not found", int((status == "NOT FOUND").sum()))
    st.caption(f"Finished in {res['minutes']} min.")

    if found.any():
        st.write("**Found via:**")
        st.dataframe(out.loc[found, "Abstract source"].value_counts().rename_axis("Source")
                     .reset_index(name="Studies"), hide_index=True, use_container_width=True)

    base = up.name.rsplit(".", 1)[0]
    st.download_button("⬇️ Download Excel with abstracts", data=res["xlsx"],
                       file_name=f"{base}_with_abstracts.xlsx", type="primary", use_container_width=True,
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    st.caption("The file has 3 sheets: **Papers** (all studies, abstracts filled in your abstract column, "
               "new columns at the end), **Check manually** (not found, with reasons and links) and **Summary**.")

    nf = out[status == "NOT FOUND"]
    if len(nf):
        with st.expander(f"Studies not found ({len(nf)}) - check these by hand"):
            show = [cols["title"], "Reason / what to check manually", "Source link", "Google Scholar link"]
            st.dataframe(nf[show], hide_index=True, use_container_width=True,
                         column_config={"Source link": st.column_config.LinkColumn(),
                                        "Google Scholar link": st.column_config.LinkColumn()})

st.divider()
st.caption("Abstracts come from public databases (PubMed/NCBI, Europe PMC, OpenAlex, Semantic Scholar, Crossref, "
           "ClinicalTrials.gov) and journal pages that allow tools. Always check matches marked "
           "'compare Matched title' before relying on them.")
