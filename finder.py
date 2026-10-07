# =====================================================================
#  ABSTRACT FINDER - core search engine (used by the Streamlit app, app.py)
#  Same logic as the Colab script abstract_finder_colab.py.
# =====================================================================

# ---------------- default settings (the app changes these via configure()) ----
YOUR_EMAIL     = "your.email@example.com"  # sent politely with requests (optional)
NCBI_API_KEY   = ""      # optional free key from your NCBI account -> faster PubMed
S2_API_KEY     = ""      # optional free Semantic Scholar key -> fewer "did not respond"
ONLY_MISSING   = True    # True = only fill empty abstracts; False = re-fetch ALL abstracts
REFETCH_SHORT  = True    # also re-check abstracts that are very short or look like junk
TRY_JOURNAL_PAGES = True # last step: read the abstract from the journal web page (via DOI)
SHEET          = 0       # sheet to read: 0 = first sheet, or the sheet name in quotes
TITLE_MATCH_THRESHOLD = 0.88
# ---------------------------------------------------------------------

import re, time, html, io, difflib
import xml.etree.ElementTree as ET
import requests
import pandas as pd

try:
    from tqdm.auto import tqdm
except ImportError:
    tqdm = lambda x, **k: x

S = requests.Session()
S.headers.update({"User-Agent": f"AbstractFinder/2.0 (mailto:{YOUR_EMAIL})"})

def configure(email="", ncbi_key="", s2_key="", only_missing=True, refetch_short=True, journal_pages=True):
    """Apply settings chosen in the app."""
    global YOUR_EMAIL, NCBI_API_KEY, S2_API_KEY, ONLY_MISSING, REFETCH_SHORT, TRY_JOURNAL_PAGES
    global NCBI_PAUSE, PAGE_UA
    YOUR_EMAIL = email.strip() or "your.email@example.com"
    NCBI_API_KEY, S2_API_KEY = ncbi_key.strip(), s2_key.strip()
    ONLY_MISSING, REFETCH_SHORT, TRY_JOURNAL_PAGES = only_missing, refetch_short, journal_pages
    S.headers.update({"User-Agent": f"AbstractFinder/2.0 (mailto:{YOUR_EMAIL})"})
    NCBI_PAUSE = 0.12 if NCBI_API_KEY else 0.4
    PAGE_UA = f"AbstractFinder/2.0 (academic abstract lookup; mailto:{YOUR_EMAIL})"

# =====================================================================
# 1. small helpers
# =====================================================================
def get(url, params=None, tries=4, pause=0.0, accept_json=True, headers=None):
    """GET with retries on rate limits / temporary errors."""
    last = None
    for i in range(tries):
        try:
            if pause:
                time.sleep(pause)
            r = S.get(url, params=params, timeout=30, headers=headers)
            if r.status_code == 404:
                return None
            if r.status_code == 429:
                time.sleep(5 * (i + 1))
                last = "rate limited"
                continue
            if r.status_code in (500, 502, 503, 504):
                time.sleep(2 * (i + 1))
                last = f"server error {r.status_code}"
                continue
            r.raise_for_status()
            return r.json() if accept_json else r.text
        except requests.exceptions.RequestException as e:
            last = type(e).__name__
            if i == tries - 1:
                break
            time.sleep(2 * (i + 1))
    raise RuntimeError(last or "no response")

def is_blank(v):
    return v is None or (isinstance(v, float) and pd.isna(v)) or str(v).strip() in ("", "nan", "None", "NaT")

def clean_title(t):
    t = html.unescape(str(t or "")).strip()
    t = re.sub(r"<[^>]+>", " ", t)
    # remove footnote markers stuck to the end, e.g. "...controlled trial 1,4" or "trial*"
    t = re.sub(r"\s+(\d+(?:\s*,\s*\d+)+|[*†‡§]+|[¹²³⁴⁵⁶⁷⁸⁹⁰,]+)\s*$", "", t)
    t = t.strip(" .")
    return t

def norm(t):
    t = html.unescape(str(t or "")).lower()
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()

STOP = set("a an the of and or in on for to with by at from as is are was were be "
           "effect effects study studies its into than versus vs after".split())

def key_words(title, n=12):
    return [w for w in norm(title).split() if len(w) > 3 and w not in STOP][:n]

def title_score(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    ratio = difflib.SequenceMatcher(None, a, b).ratio()
    # a title contained inside another counts only if the lengths are similar
    if (a in b or b in a) and min(len(a), len(b)) / max(len(a), len(b)) >= 0.85:
        ratio = max(ratio, 0.95)
    return round(ratio, 3)

def clean_abstract(t):
    t = html.unescape(str(t or ""))
    t = re.sub(r"</?jats:[a-z]+[^>]*>", " ", t)
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"^(abstract|summary)[\s:.-]+", "", t, flags=re.I)
    return t

def looks_like_abstract(t):
    t = str(t or "").strip()
    if len(t) < 100 or t.startswith("[No abstract") or t.upper() == "NO ABSTRACT":
        return False
    if len(t) < 300 and re.search(r"doi\.org|https?://|학위논문|thesis \(|\bpp?\.\s*\d", t, re.I):
        return False          # citation line / catalogue note, not an abstract
    return True

def surname(author_field):
    """First author's surname from 'Last, First; ...' or 'First Last and ...' styles."""
    a = str(author_field or "").strip()
    if not a or a.lower() == "nan":
        return ""
    first = re.split(r";| and |\|", a)[0].strip()
    if "," in first:
        s = first.split(",")[0]
    else:
        parts = first.split()
        s = parts[-1] if parts else ""
        if len(parts) > 1 and len(s.replace(".", "")) <= 2:   # "Smith J" style
            s = parts[0]
    s = norm(s)
    return s if len(s) >= 2 and not re.fullmatch(r"[a-z]*\d+[a-z0-9]*", s) else ""

def year_of(v):
    m = re.search(r"(19|20)\d{2}", str(v or ""))
    return int(m.group(0)) if m else None

NOTE_TYPES = ("comment", "letter", "editorial", "erratum", "correction", "retraction",
              "reply", "news", "paratext", "corrigendum")
NOTE_TITLE = re.compile(r"^\s*(re:|reply|response to|in response|comment on|commentary on|"
                        r"erratum|correction to|corrigendum|letter to)", re.I)

def is_note(cand):
    types = " ".join(cand.get("types") or []).lower()
    return any(t in types for t in NOTE_TYPES) or bool(NOTE_TITLE.match(cand.get("title") or ""))

DOI_RE  = re.compile(r"10\.\d{4,9}/[^\s\"'<>]+", re.I)
PMID_RE = re.compile(r"(?:pubmed\.ncbi\.nlm\.nih\.gov/|PMID[:\s]*)(\d{5,9})", re.I)
REG_PATTERNS = {
    "ClinicalTrials.gov": (r"\bNCT\d{8}\b",               "https://clinicaltrials.gov/study/{}"),
    "DRKS (Germany)":     (r"\bDRKS\d{8}\b",              "https://drks.de/search/en/trial/{}"),
    "CTRI (India)":       (r"\bCTRI/\d{4}/\d{2,3}/\d+\b", "https://ctri.nic.in/Clinicaltrials/advancesearchmain.php"),
    "IRCT (Iran)":        (r"\bIRCT\d+N\d+\b",            "https://irct.behdasht.gov.ir/search/result?query={}"),
    "ANZCTR (Aus/NZ)":    (r"\bACTRN\d{14}\b",            "https://www.anzctr.org.au/TrialSearch.aspx?searchTxt={}"),
    "ISRCTN":             (r"\bISRCTN\d{8}\b",            "https://www.isrctn.com/{}"),
    "CRIS (Korea)":       (r"\bKCT\d{7}\b",               "https://cris.nih.go.kr/cris/search/listDetail.do?searchWord={}"),
    "ReBEC (Brazil)":     (r"\bRBR-\w+\b",                "https://ensaiosclinicos.gov.br/rg/{}"),
    "PACTR (Africa)":     (r"\bPACTR\d+\b",               "https://pactr.samrc.ac.za/Search.aspx"),
    "ChiCTR (China)":     (r"\bChiCTR[\w-]+\b",           "https://www.chictr.org.cn/searchprojEN.html"),
    "TCTR (Thailand)":    (r"\bTCTR\d+\b",                "https://www.thaiclinicaltrials.org/"),
    "UMIN/jRCT (Japan)":  (r"\b(?:UMIN\d{9}|jRCT\w+)\b",   "https://rctportal.niph.go.jp/en/"),
}

def find_registry(text):
    for name, (pat, link) in REG_PATTERNS.items():
        m = re.search(pat, text, re.I)
        if m:
            return name, m.group(0), link.format(m.group(0))
    return None

def scholar_link(title):
    return "https://scholar.google.com/scholar?q=" + requests.utils.quote(f'"{str(title)[:200]}"')

# =====================================================================
# 2. choosing the right candidate (shared by all databases)
# =====================================================================
def judge(cand, q):
    """Return (accepted?, score, method) for one candidate record."""
    if q["pmid"] and cand.get("pmid") and str(cand["pmid"]) == q["pmid"]:
        return True, 1.0, "PMID"
    if q["doi"] and cand.get("doi") and cand["doi"].lower() == q["doi"].lower():
        return True, 1.0, "DOI"
    s = title_score(q["title"], cand.get("title"))
    au_ok = None
    if q["author"] and cand.get("authors"):
        au_ok = any(f" {q['author']} " in f" {norm(a)} " for a in cand["authors"][:3] if norm(a))
    yr_ok = None
    if q["year"] and cand.get("year"):
        try:
            yr_ok = abs(int(cand["year"]) - q["year"]) <= 1
        except (TypeError, ValueError):
            yr_ok = None
    method = "Title" + (" + author" if au_ok else "") + (" + year" if yr_ok else "")
    if au_ok is False:                                 # first author does not match
        return (s >= 0.95 and yr_ok is not False), s, method
    if yr_ok is False and s < 0.95:                    # year clearly different
        return False, s, method
    if s >= TITLE_MATCH_THRESHOLD:
        return True, s, method
    if s >= 0.80 and au_ok and yr_ok:                  # slightly different title, same author+year
        return True, s, method
    return False, s, method

def choose(cands, q, src, note):
    """Pick the best acceptable candidate. Notes/letters are skipped unless the
    paper we are looking for is itself such an item."""
    query_is_note = bool(NOTE_TITLE.match(q["title"] or ""))
    good = []
    best_rejected = 0
    for c in cands:
        ok, s, m = judge(c, q)
        if ok:
            good.append((s, m, c))
        else:
            best_rejected = max(best_rejected, s)
    if not good:
        if cands and best_rejected > 0:
            note.append(f"{src}: closest record only {best_rejected} similar (rejected)")
        return None
    good.sort(key=lambda x: x[0], reverse=True)
    real = [g for g in good if not is_note(g[2])]
    exact_id = [g for g in good if g[1] in ("PMID", "DOI")]
    if exact_id:
        pick = exact_id[0]
    elif real:
        pick = real[0]
    elif query_is_note:
        pick = good[0]
    elif "author" in good[0][1]:
        # same first author: the paper we want IS this editorial/letter/comment
        s, m, c = good[0]
        note.append(f"{src}: paper is a {', '.join(c.get('types') or ['note'])}")
        return {"no_abstract": True, "types": c.get("types"), "pmid": c.get("pmid"), "doi": c.get("doi"),
                "title": c.get("title"), "link": c.get("link"), "is_itself_note": True}
    else:
        # only a letter/comment/editorial by someone else with this title was found
        s, m, c = good[0]
        note.append(f"{src}: only found a {', '.join(c.get('types') or ['note'])} with this title "
                    f"(not used)")
        return {"no_abstract": True, "types": c.get("types"), "pmid": c.get("pmid"), "doi": c.get("doi")}
    s, m, c = pick
    if is_note(c) and not looks_like_abstract(c.get("abstract")):
        note.append(f"{src}: record is a {', '.join(c.get('types') or ['note'])} - has no abstract")
        return {"no_abstract": True, "types": c.get("types"), "pmid": c.get("pmid"), "doi": c.get("doi"),
                "title": c.get("title"), "link": c.get("link")}
    if is_note(c) and "editorial" in " ".join(c.get("types") or []).lower():
        note.append(f"{src}: editorial - text returned is not an abstract")
        return {"no_abstract": True, "types": c.get("types"), "pmid": c.get("pmid"), "doi": c.get("doi"),
                "title": c.get("title"), "link": c.get("link")}
    ab = clean_abstract(c.get("abstract"))
    res = {"source": src, "link": c.get("link", ""), "method": m, "score": s,
           "pmid": c.get("pmid") or "", "doi": c.get("doi") or "", "title": c.get("title", ""),
           "types": c.get("types")}
    if looks_like_abstract(ab):
        res["abstract"] = ab
        return res
    note.append(f"{src}: record found but it has no abstract (publisher did not share it)")
    res["no_abstract"] = True
    return res

# =====================================================================
# 3. the databases
# =====================================================================
NCBI = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
NCBI_PAUSE = 0.12 if NCBI_API_KEY else 0.4

def ncbi(endpoint, extra, accept_json=True):
    p = {"tool": "AbstractFinder", "email": YOUR_EMAIL}
    if NCBI_API_KEY:
        p["api_key"] = NCBI_API_KEY
    p.update(extra)
    return get(NCBI + endpoint, p, pause=NCBI_PAUSE, accept_json=accept_json)

def pubmed_records(pmids):
    if not pmids:
        return []
    xml = ncbi("efetch.fcgi", {"db": "pubmed", "id": ",".join(pmids), "retmode": "xml"}, accept_json=False)
    out = []
    if not xml:
        return out
    for art in ET.fromstring(xml).findall(".//PubmedArticle"):
        pmid = art.findtext(".//MedlineCitation/PMID")
        te = art.find(".//ArticleTitle")
        title = "".join(te.itertext()) if te is not None else ""
        parts = []
        for ab in art.findall(".//Abstract/AbstractText"):
            txt = "".join(ab.itertext()).strip()
            lab = ab.get("Label")
            parts.append(f"{lab}: {txt}" if lab and txt else txt)
        doi = ""
        for aid in art.findall(".//PubmedData/ArticleIdList/ArticleId"):
            if aid.get("IdType") == "doi":
                doi = (aid.text or "").strip()
        authors = [f"{a.findtext('ForeName') or ''} {a.findtext('LastName') or ''}".strip()
                   for a in art.findall(".//AuthorList/Author") if a.findtext("LastName")]
        yr = art.findtext(".//JournalIssue/PubDate/Year") or art.findtext(".//ArticleDate/Year") or \
             (re.search(r"\d{4}", art.findtext(".//JournalIssue/PubDate/MedlineDate") or "") or [None])[0]
        out.append({"pmid": pmid, "title": title, "abstract": " ".join(parts), "doi": doi,
                    "authors": authors, "year": int(yr) if yr and str(yr).isdigit() else None,
                    "types": [p.text for p in art.findall(".//PublicationType") if p.text],
                    "link": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"})
    return out

def pubmed_ids(term, n=5):
    j = ncbi("esearch.fcgi", {"db": "pubmed", "term": term, "retmode": "json", "retmax": n})
    return (j or {}).get("esearchresult", {}).get("idlist", [])

def src_pubmed(q, note):
    if q["pmid"]:
        r = choose(pubmed_records([q["pmid"]]), q, "PubMed", note)
        if r:
            return r
    ids = []
    if q["doi"]:
        ids += pubmed_ids(f'"{q["doi"]}"[doi]', 2)
    if not ids and q["title"]:
        kw = key_words(q["title"])
        terms = []
        if kw and q["author"]:
            terms.append(" AND ".join(f"{w}[Title]" for w in kw) + f' AND {q["author"]}[Author]')
        terms.append(f'{norm(q["title"])}[Title]')
        if kw:
            terms.append(" AND ".join(f"{w}[Title]" for w in kw))
        for t in terms:
            for i in pubmed_ids(t, 5):
                if i not in ids:
                    ids.append(i)
            if len(ids) >= 5:
                break
    return choose(pubmed_records(ids[:10]), q, "PubMed", note) if ids else None

def src_europepmc(q, note):
    base = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
    queries = []
    if q["doi"]:
        queries.append(f'DOI:"{q["doi"]}"')
    if q["title"]:
        t = f'TITLE:"{norm(q["title"])}"'
        queries.append(t + (f' AND AUTH:"{q["author"]}"' if q["author"] else ""))
        queries.append(t)
    cands = []
    for qq in queries:
        j = get(base, {"query": qq, "resultType": "core", "format": "json", "pageSize": 5})
        for r in (j or {}).get("resultList", {}).get("result", []):
            cands.append({"title": r.get("title"), "abstract": r.get("abstractText"),
                          "pmid": r.get("pmid"), "doi": r.get("doi"),
                          "authors": [a.get("fullName", "") for a in (r.get("authorList") or {}).get("author", [])]
                                     or [x.strip() for x in str(r.get("authorString", "")).split(",")],
                          "year": year_of(r.get("pubYear")),
                          "types": (r.get("pubTypeList") or {}).get("pubType", []),
                          "link": f"https://europepmc.org/article/{r.get('source')}/{r.get('id')}"})
        if cands:
            break
    return choose(cands, q, "Europe PMC", note) if cands else None

def oa_abstract(inv):
    if not inv:
        return ""
    pos = {i: w for w, idxs in inv.items() for i in idxs}
    return " ".join(pos[i] for i in sorted(pos))

def oa_cand(w):
    doi = str(w.get("doi") or "").replace("https://doi.org/", "")
    pmid = str((w.get("ids") or {}).get("pmid") or "").rstrip("/").split("/")[-1]
    return {"title": w.get("title"), "abstract": oa_abstract(w.get("abstract_inverted_index")),
            "doi": doi, "pmid": pmid if pmid.isdigit() else "",
            "authors": [a.get("author", {}).get("display_name", "") for a in w.get("authorships", [])],
            "year": w.get("publication_year"), "types": [w.get("type") or ""],
            "link": w.get("doi") or (w.get("primary_location") or {}).get("landing_page_url") or w.get("id")}

def src_openalex(q, note):
    base = "https://api.openalex.org/works"
    cands = []
    if q["doi"]:
        j = get(f"{base}/https://doi.org/{q['doi']}", {"mailto": YOUR_EMAIL})
        if j:
            cands.append(oa_cand(j))
    if not cands and q["pmid"]:
        j = get(f"{base}/pmid:{q['pmid']}", {"mailto": YOUR_EMAIL})
        if j:
            cands.append(oa_cand(j))
    if not cands and q["title"]:
        j = get(base, {"search": norm(q["title"])[:250], "per-page": 8, "mailto": YOUR_EMAIL})
        cands = [oa_cand(w) for w in (j or {}).get("results", [])]
    return choose(cands, q, "OpenAlex", note) if cands else None

def s2_cand(p):
    ext = p.get("externalIds") or {}
    return {"title": p.get("title"), "abstract": p.get("abstract"), "doi": ext.get("DOI", ""),
            "pmid": str(ext.get("PubMed", "")), "authors": [a.get("name", "") for a in p.get("authors") or []],
            "year": p.get("year"), "types": p.get("publicationTypes") or [], "link": p.get("url", "")}

def src_semantic(q, note):
    base = "https://api.semanticscholar.org/graph/v1/paper"
    flds = "title,abstract,url,externalIds,year,authors,publicationTypes"
    hdr = {"x-api-key": S2_API_KEY} if S2_API_KEY else None
    pause = 0.2 if S2_API_KEY else 1.2
    cands = []
    for pid in ([f"PMID:{q['pmid']}"] if q["pmid"] else []) + ([f"DOI:{q['doi']}"] if q["doi"] else []):
        j = get(f"{base}/{pid}", {"fields": flds}, pause=pause, headers=hdr)
        if j:
            cands.append(s2_cand(j))
            break
    if not cands and q["title"]:
        j = get(f"{base}/search", {"query": norm(q["title"])[:250], "fields": flds, "limit": 5},
                pause=pause, headers=hdr)
        cands = [s2_cand(p) for p in (j or {}).get("data", []) or []]
    return choose(cands, q, "Semantic Scholar", note) if cands else None

def cr_cand(c):
    yr = None
    for k in ("published-print", "published-online", "issued"):
        dp = (c.get(k) or {}).get("date-parts") or [[None]]
        if dp and dp[0] and dp[0][0]:
            yr = dp[0][0]
            break
    return {"title": (c.get("title") or [""])[0], "abstract": c.get("abstract"), "doi": c.get("DOI", ""),
            "authors": [f"{a.get('given', '')} {a.get('family', '')}".strip() for a in c.get("author", [])],
            "year": yr, "types": [c.get("type") or ""],
            "link": f"https://doi.org/{c.get('DOI')}" if c.get("DOI") else ""}

def src_crossref(q, note):
    base = "https://api.crossref.org/works"
    cands = []
    if q["doi"]:
        j = get(f"{base}/{q['doi']}", {"mailto": YOUR_EMAIL})
        if j and j.get("message"):
            cands.append(cr_cand(j["message"]))
    if not cands and q["title"]:
        bib = " ".join(x for x in [q["title"], q["author"], str(q["year"] or "")] if x)
        j = get(base, {"query.bibliographic": bib[:300], "rows": 5, "mailto": YOUR_EMAIL})
        cands = [cr_cand(c) for c in (j or {}).get("message", {}).get("items", [])]
    return choose(cands, q, "Crossref (publisher)", note) if cands else None

def src_clinicaltrials(nct, note):
    j = get(f"https://clinicaltrials.gov/api/v2/studies/{nct}")
    if not j:
        note.append("ClinicalTrials.gov: ID not found")
        return None
    p = j.get("protocolSection", {})
    d = p.get("descriptionModule", {})
    st = p.get("statusModule", {})
    txt = clean_abstract(" ".join(x for x in [d.get("briefSummary"), d.get("detailedDescription")] if x))
    refs = [r for r in p.get("referencesModule", {}).get("references", []) if r.get("type") in ("RESULT", "DERIVED")]
    extra = (f"Trial registration. Registry status: {st.get('overallStatus', '')}; results posted on registry: "
             f"{'YES' if j.get('hasResults') else 'no'}")
    if refs:
        extra += "; linked publication(s): " + " | ".join(
            f"PMID {r.get('pmid')}" if r.get("pmid") else r.get("citation", "")[:80] for r in refs)
    if txt:
        return {"abstract": txt, "source": "ClinicalTrials.gov (registry summary, not a journal abstract)",
                "link": f"https://clinicaltrials.gov/study/{nct}", "method": "Registry ID", "score": "",
                "pmid": "", "doi": "", "title": p.get("identificationModule", {}).get("officialTitle", ""),
                "extra": extra}
    note.append(extra)
    return None

# ---------------------------------------------------------------------
# last step: the journal's own web page (via the DOI link)
# ---------------------------------------------------------------------
from urllib.parse import urlparse
from urllib import robotparser
_robots = {}
PAGE_UA = f"AbstractFinder/2.0 (academic abstract lookup; mailto:{YOUR_EMAIL})"

def page_allowed(url):
    pr = urlparse(url)
    base = f"{pr.scheme}://{pr.netloc}"
    if base not in _robots:
        rp = robotparser.RobotFileParser()
        try:
            r = S.get(base + "/robots.txt", timeout=20, headers={"User-Agent": PAGE_UA})
            rp.parse([] if r.status_code >= 400 else r.text.splitlines())
        except requests.RequestException:
            rp = None                       # robots.txt unreadable -> be safe, skip
        _robots[base] = rp
    rp = _robots[base]
    return bool(rp) and rp.can_fetch(PAGE_UA, url)

def _page_clean(t):
    t = re.sub(r"<[^>]+>", " ", html.unescape(str(t or "")))
    t = re.sub(r"\s+", " ", t).strip()
    return re.sub(r"^(abstract|summary)[\s:.-]+", "", t, flags=re.I)

def _page_abstract(page):
    for n in ["citation_abstract", "dc.description", "dcterms.abstract", "og:description",
              "description", "twitter:description"]:
        for pat in (rf'<meta[^>]+(?:name|property)=["\']{re.escape(n)}["\'][^>]*content=["\']([^"\']+)["\']',
                    rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:name|property)=["\']{re.escape(n)}["\']'):
            m = re.search(pat, page, re.I | re.S)
            if m and len(_page_clean(m.group(1))) > 150:
                return _page_clean(m.group(1)), n
    m = re.search(r'<(?:section|div)[^>]+(?:class|id)=["\'][^"\']*abstract[^"\']*["\'][^>]*>(.*?)</(?:section|div)>',
                  page, re.I | re.S)
    if m and len(_page_clean(m.group(1))) > 150:
        return _page_clean(m.group(1)), "abstract section"
    return None, None

def src_journal_page(doi, title, note):
    url = "https://doi.org/" + doi
    try:
        time.sleep(2)
        r = S.get(url, timeout=30, allow_redirects=True, headers={"User-Agent": PAGE_UA,
                                                                  "Accept": "text/html,application/xhtml+xml"})
    except requests.RequestException as e:
        note.append(f"Journal website: could not open ({type(e).__name__})")
        return None
    final = r.url
    host = urlparse(final).netloc
    if not page_allowed(final):
        note.append(f"Journal website ({host}): site rules do not allow tools - open the link yourself")
        return {"no_abstract": True, "link": final}
    if r.status_code in (401, 403):
        note.append(f"Journal website ({host}): blocked (HTTP {r.status_code}) - open the link yourself")
        return {"no_abstract": True, "link": final}
    if r.status_code >= 400:
        note.append(f"Journal website ({host}): page error (HTTP {r.status_code})")
        return None
    page = r.text
    if re.search(r"captcha|are you a robot|verify you are human|cf-challenge", page, re.I):
        note.append(f"Journal website ({host}): robot check shown - open the link yourself")
        return {"no_abstract": True, "link": final}
    if "linkinghub.elsevier.com" in host:
        note.append("Journal website: Elsevier forwarding page (ScienceDirect blocks tools) - open the link yourself")
        return {"no_abstract": True, "link": final}
    ab, how = _page_abstract(page)
    if not ab or not looks_like_abstract(ab):
        note.append(f"Journal website ({host}): page opened but no abstract on it")
        return {"no_abstract": True, "link": final}
    # make sure the page is the same paper (title on page vs our title)
    tm = re.search(r'<meta[^>]+name=["\'](?:citation_title|dc.title)["\'][^>]*content=["\']([^"\']+)["\']', page, re.I)
    if tm and title and title_score(title, tm.group(1)) < 0.6:
        note.append(f"Journal website ({host}): page title does not match - not used")
        return {"no_abstract": True, "link": final}
    extra = "Abstract read from the journal web page"
    if how in ("og:description", "description", "twitter:description"):
        extra += " (page summary tag - may be shortened; compare with the page)"
    return {"abstract": ab, "source": "Journal website", "link": final, "method": "DOI -> journal page",
            "score": round(title_score(title, tm.group(1)), 3) if tm and title else "", "pmid": "", "doi": doi,
            "title": _page_clean(tm.group(1)) if tm else "", "extra": extra}

SOURCES = [("PubMed", src_pubmed), ("Europe PMC", src_europepmc), ("OpenAlex", src_openalex),
           ("Semantic Scholar", src_semantic), ("Crossref", src_crossref)]

# =====================================================================
# 4. one paper
# =====================================================================
def find_abstract(q, all_text):
    note, meta = [], {}
    reg = find_registry(all_text)
    if reg and reg[0] == "ClinicalTrials.gov":
        try:
            r = src_clinicaltrials(reg[1], note)
            if r:
                return r, note, reg, meta
        except Exception as e:
            note.append(f"ClinicalTrials.gov: did not respond ({e})")
    for name, fn in SOURCES:
        try:
            r = fn(q, note)
        except Exception as e:
            note.append(f"{name}: did not respond ({e})")
            continue
        if r and r.get("no_abstract"):
            for k in ("pmid", "doi", "title", "link", "types"):
                if r.get(k) and not meta.get(k):
                    meta[k] = r[k]
            continue
        if r:
            # carry over IDs learned from earlier databases
            for k in ("pmid", "doi"):
                if not r.get(k) and meta.get(k):
                    r[k] = meta[k]
            return r, note, reg, meta
    doi = q["doi"] or meta.get("doi")
    if TRY_JOURNAL_PAGES and doi and not str(doi).lower().startswith("10.1002/central"):
        r = src_journal_page(doi, q["title"], note)
        if r and not r.get("no_abstract"):
            for k in ("pmid",):
                if meta.get(k):
                    r[k] = meta[k]
            return r, note, reg, meta
        if r and r.get("link"):
            meta["link"] = r["link"]
    return None, note, reg, meta

def explain_not_found(q, note, reg, meta):
    reasons = []
    types = " ".join(meta.get("types") or []).lower()
    if any(k in types for k in ("editorial", "comment", "letter", "erratum", "news")) and \
            not any("only found a" in n for n in note):
        reasons.append(f"Paper type ({', '.join(meta['types'])}) normally has NO abstract - no manual check needed")
    if reg and reg[0] != "ClinicalTrials.gov":
        reasons.append(f"Trial registration ({reg[0]}, {reg[1]}). Registries have no journal abstract and this "
                       f"registry cannot be searched automatically - open the registry page to read the summary "
                       f"and check for posted results / linked publications")
    indexed = any("record found" in n or "only found a" in n for n in note) or meta.get("pmid") or meta.get("doi")
    if not reasons:
        if any("only found a" in n for n in note):
            reasons.append("Databases only returned a letter/comment/reply with the same title, not the paper "
                           "itself - search Google Scholar for the original paper")
        elif indexed:
            reasons.append("Paper IS indexed, but no database has its abstract (publisher did not share it, "
                           "paywalled, or it is a conference abstract) - open the Source link / journal page")
        elif not reg:
            reasons.append("Not matched in PubMed, Europe PMC, OpenAlex, Semantic Scholar or Crossref - likely a "
                           "non-indexed (e.g. regional) journal, conference abstract, thesis or book chapter, or "
                           "the title in the file differs from the published title - try the Google Scholar link")
    if not q["doi"] and not q["pmid"]:
        reasons.append("No DOI or PMID in the file" + (", searched by title + author + year" if q["author"]
                                                      else ", searched by title only"))
    if len(norm(q["title"])) < 25:
        reasons.append("Title is very short/generic, so automatic matching is unreliable")
    down = [n.split(":")[0] for n in note if "did not respond" in n]
    if down:
        reasons.append("These databases did not respond: " + ", ".join(down) + " - re-running later may find it")
    detail = "; ".join(n for n in note if "did not respond" not in n)
    return " | ".join(reasons) + (f"  [Details: {detail}]" if detail else "")

# =====================================================================
# 5. column detection
# =====================================================================
BAD_COL = ("abbrev", "short", "publication", "source", "journal", "series", "book", "conference",
           "editor", "date", "added", "modified", "count", "access")

def pick(df, names):
    low = {str(c).lower().strip(): c for c in df.columns}
    for n in names:
        if n in low:
            return low[n]
    for n in names:
        if len(n) < 4:
            continue
        for lc, c in low.items():
            if n in lc and not any(b in lc for b in BAD_COL):
                return c
    return None

# =====================================================================
# 6. run on the whole file
# =====================================================================
OUT_COLS = ["Abstract status", "Abstract source", "Source link", "PMID found", "DOI found", "Matched title",
            "Match method", "Title match score", "Reason / what to check manually", "Google Scholar link"]

def detect_columns(df):
    """Guess which column holds each piece of information."""
    return {
        "title":    pick(df, ["title", "article title", "document title", "paper title", "study title", "ti"]),
        "abstract": pick(df, ["abstract note", "abstract", "abstracts", "ab"]),
        "doi":      pick(df, ["doi", "do"]),
        "pmid":     pick(df, ["pmid", "pubmed id", "pubmed_id", "pm"]),
        "author":   pick(df, ["author", "authors", "author(s)", "first author", "au"]),
        "year":     pick(df, ["publication year", "year", "pub year", "py"]),
    }

def run(df, cols=None, progress=None, should_stop=None):
    """Fill abstracts. cols = column mapping (from detect_columns, maybe edited);
    progress(done, total, counts) is called after every paper."""
    cols = cols or detect_columns(df)
    c_title, c_abs, c_doi = cols.get("title"), cols.get("abstract"), cols.get("doi")
    c_pmid, c_auth, c_year = cols.get("pmid"), cols.get("author"), cols.get("year")
    if c_title is None:
        raise ValueError("Could not find a Title column. Columns are: " + ", ".join(map(str, df.columns)))
    if c_abs is None:
        c_abs = "Abstract"
        df[c_abs] = ""

    df[c_abs] = pd.Series(df[c_abs].tolist(), index=df.index, dtype=object)
    for c in OUT_COLS:
        df[c] = pd.Series([""] * len(df), index=df.index, dtype=object)

    def setv(i, col, val):
        df.at[df.index[i], col] = val

    counts = {"Already in file": 0, "FOUND": 0, "NOT FOUND": 0}
    n = len(df)

    def tick(i):
        st = str(df.at[df.index[i], "Abstract status"])
        key = "FOUND" if st.startswith("FOUND") else st
        if key in counts:
            counts[key] += 1
        if progress:
            progress(i + 1, n, counts)

    for i in range(n):
        if should_stop and should_stop():
            break
        if i > 0:
            tick(i - 1)
        row = df.iloc[i]
        raw_title = "" if is_blank(row[c_title]) else str(row[c_title])
        title = clean_title(raw_title)
        existing = "" if is_blank(row[c_abs]) else str(row[c_abs]).strip()
        all_text = " ".join("" if is_blank(v) else str(v) for v in row.values)

        doi = ""
        if c_doi and not is_blank(row[c_doi]):
            m = DOI_RE.search(str(row[c_doi]))
            doi = m.group(0) if m else ""
        if not doi:
            m = DOI_RE.search(all_text)
            doi = m.group(0) if m else ""
        doi = doi.rstrip(".,;)]")
        pmid = ""
        if c_pmid and not is_blank(row[c_pmid]):
            pmid = re.sub(r"\D", "", str(row[c_pmid]).split(".")[0])
        if not pmid:
            m = PMID_RE.search(all_text)
            pmid = m.group(1) if m else ""
        q = {"title": title, "doi": doi, "pmid": pmid,
             "author": surname(row[c_auth]) if c_auth else "",
             "year": year_of(row[c_year]) if c_year else None}

        setv(i, "Google Scholar link", scholar_link(title))
        setv(i, "PMID found", pmid)
        setv(i, "DOI found", doi)

        has_good = looks_like_abstract(existing)
        if ONLY_MISSING and has_good and not (REFETCH_SHORT and len(existing) < 250):
            setv(i, "Abstract status", "Already in file")
            setv(i, "Abstract source", "Original file")
            continue
        if not title and not doi and not pmid:
            setv(i, "Abstract status", "NOT FOUND")
            setv(i, "Reason / what to check manually", "Row has no title, DOI or PMID")
            continue

        res, note, reg, meta = find_abstract(q, all_text)

        if res and has_good and len(res["abstract"]) <= len(existing):
            res = None                                  # keep the original short abstract
        if res:
            setv(i, c_abs, res["abstract"])
            setv(i, "Abstract status", "FOUND" if not has_good else "FOUND (replaced short/partial abstract)")
            setv(i, "Abstract source", res["source"])
            setv(i, "Source link", res.get("link", ""))
            setv(i, "PMID found", res.get("pmid") or pmid)
            setv(i, "DOI found", res.get("doi") or doi)
            setv(i, "Matched title", res.get("title", ""))
            setv(i, "Match method", res.get("method", ""))
            setv(i, "Title match score", res.get("score", ""))
            if res.get("extra"):
                setv(i, "Reason / what to check manually", res["extra"])
            elif str(res.get("method", "")).startswith("Title") and (res.get("score") or 1) < 0.95:
                setv(i, "Reason / what to check manually",
                     "Matched by search, titles not identical - compare 'Matched title' with your title")
        elif has_good:
            setv(i, "Abstract status", "Already in file")
            setv(i, "Abstract source", "Original file")
            setv(i, "Reason / what to check manually",
                 "Abstract in file is short - may be cut off; no fuller version found")
        else:
            setv(i, "Abstract status", "NOT FOUND")
            setv(i, "Reason / what to check manually", explain_not_found(q, note, reg, meta))
            setv(i, "PMID found", meta.get("pmid") or pmid)
            setv(i, "DOI found", meta.get("doi") or doi)
            setv(i, "Matched title", meta.get("title", ""))
            if reg:
                setv(i, "Source link", reg[2])
            elif meta.get("link"):
                setv(i, "Source link", meta["link"])
            elif meta.get("pmid"):
                setv(i, "Source link", f"https://pubmed.ncbi.nlm.nih.gov/{meta['pmid']}/")
            elif meta.get("doi") or doi:
                setv(i, "Source link", f"https://doi.org/{meta.get('doi') or doi}")
    if n:
        tick(n - 1)
    return df

def save(df, path):
    from openpyxl.styles import PatternFill, Font
    st = df["Abstract status"].value_counts().rename_axis("Status").reset_index(name="Count")
    src = (df.loc[df["Abstract status"].str.startswith("FOUND"), "Abstract source"].value_counts()
           .rename_axis("Status").reset_index(name="Count"))
    src["Status"] = "Found via " + src["Status"]
    summ = pd.concat([st, pd.DataFrame([{"Status": "", "Count": ""}]), src])
    with pd.ExcelWriter(path, engine="openpyxl") as w:
        df.to_excel(w, sheet_name="Papers", index=False)
        df[df["Abstract status"] == "NOT FOUND"].to_excel(w, sheet_name="Check manually", index=False)
        summ.to_excel(w, sheet_name="Summary", index=False)
        for sheet in ("Papers", "Check manually"):
            ws = w.sheets[sheet]
            cols = {c.value: c.column for c in ws[1]}
            fills = {"FOUND": "C6EFCE", "NOT FOUND": "FFC7CE", "Already in file": "EDEDED",
                     "FOUND (replaced short/partial abstract)": "C6EFCE"}
            for r in range(2, ws.max_row + 1):
                v = ws.cell(r, cols["Abstract status"]).value
                if v in fills:
                    ws.cell(r, cols["Abstract status"]).fill = PatternFill("solid", fgColor=fills[v])
                for name in ("Source link", "Google Scholar link"):
                    cell = ws.cell(r, cols[name])
                    if cell.value and str(cell.value).startswith("http"):
                        cell.hyperlink = str(cell.value)
                        cell.font = Font(color="0563C1", underline="single")
            for name, width in [("Abstract status", 16), ("Abstract source", 22), ("Source link", 36),
                                ("Matched title", 50), ("Reason / what to check manually", 70),
                                ("Google Scholar link", 28)]:
                ws.column_dimensions[ws.cell(1, cols[name]).column_letter].width = width
            ws.freeze_panes = "B2"

# =====================================================================
# 7. start
# =====================================================================
