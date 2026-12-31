"""Bibliographic lookups (level 1) and explicit keyword search (level 2).

- Crossref: DOI metadata, update notices (retractions / corrections / expressions of concern, which
  include Retraction Watch data), bibliographic search for references without a DOI.
- Europe PMC: PMCID, open-access status, publication types ("Retracted Publication").
- PMC Open Access on AWS (official open-data bucket): full-text PDFs of open-access articles.

Downloads are capped (Net.get ``max_bytes``) so a wrong or hostile response can't fill the disk.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from .http import Net

CROSSREF = "https://api.crossref.org/works"
EUROPEPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
PMC_OA_BUCKET = "https://pmc-oa-opendata.s3.amazonaws.com"
MAX_PDF_BYTES = 100 * 2**20


@dataclass
class WorkInfo:
    doi: str
    found: bool = False
    title: str | None = None
    year: int | None = None
    first_author: str | None = None
    journal: str | None = None
    updates: list[dict] = field(default_factory=list)  # {"type": "retraction", "doi": ..., "date": ...}
    pmcid: str | None = None
    pmid: str | None = None
    open_access: bool = False
    license: str | None = None  # Europe PMC's licence of the open-access copy, e.g. "cc by", "cc by-nc-nd"
    pub_types: list[str] = field(default_factory=list)

    @property
    def retracted(self) -> bool:
        return any(u["type"] == "retraction" for u in self.updates) or any(
            "retracted publication" == t.lower() for t in self.pub_types
        ) or bool(self.title and self.title.upper().startswith("RETRACTED"))

    @property
    def expression_of_concern(self) -> bool:
        return any(u["type"] in ("expression_of_concern", "expression-of-concern") for u in self.updates)


def _year(msg: dict) -> int | None:
    for key in ("published-print", "published-online", "issued", "created"):
        parts = (msg.get(key) or {}).get("date-parts") or []
        if parts and parts[0] and parts[0][0]:
            return int(parts[0][0])
    return None


def crossref_work(net: Net, doi: str) -> WorkInfo:
    info = WorkInfo(doi=doi)
    params = {"mailto": net.contact_email} if net.contact_email else None
    status, data = net.get_json(f"{CROSSREF}/{quote(doi, safe='/')}", params, purpose="reference metadata (DOI)")
    if status != 200 or not data:
        return info
    msg = data.get("message", {})
    info.found = True
    info.title = (msg.get("title") or [None])[0]
    info.year = _year(msg)
    authors = msg.get("author") or []
    info.first_author = authors[0].get("family") if authors else None
    info.journal = (msg.get("container-title") or [None])[0]
    for u in msg.get("updated-by") or []:
        info.updates.append({"type": (u.get("type") or "").lower(), "doi": u.get("DOI"),
                             "date": "-".join(str(x) for x in ((u.get("updated") or {}).get("date-parts") or [[None]])[0] if x),
                             "source": u.get("source")})
    return info


def doi_registered(net: Net, doi: str) -> bool:
    """Ask the DOI resolver itself (covers DataCite/Zenodo, mEDRA, ... not only Crossref)."""
    status, data = net.get_json(f"https://doi.org/api/handles/{quote(doi, safe='/')}", purpose="check DOI exists")
    return status == 200 and bool(data) and data.get("responseCode") == 1


def crossref_search(net: Net, citation: str) -> dict | None:
    params = {"query.bibliographic": citation[:500], "rows": 1}
    if net.contact_email:
        params["mailto"] = net.contact_email
    status, data = net.get_json(CROSSREF, params, purpose="find DOI for reference")
    items = ((data or {}).get("message") or {}).get("items") or []
    return items[0] if items else None


def europepmc_by_doi(net: Net, info: WorkInfo) -> WorkInfo:
    # "lite": the same identifiers, open-access flag and publication types; "core" adds the licence but takes up
    # to a minute per query (measured 2026-12). The licence comes from the PMC bucket when a copy is downloaded.
    status, data = net.get_json(EUROPEPMC, {"query": f'DOI:"{info.doi}"', "format": "json", "resultType": "lite",
                                            "pageSize": 1}, purpose="open-access status / retraction (DOI)")
    results = ((data or {}).get("resultList") or {}).get("result") or []
    if not results:
        return info
    _apply_epmc(info, results[0])
    return info


def _apply_epmc(info: WorkInfo, r: dict) -> None:
    info.pmcid = r.get("pmcid") or info.pmcid
    info.pmid = r.get("pmid") or info.pmid
    info.open_access = r.get("isOpenAccess") == "Y"
    info.license = (r.get("license") or "").strip().lower() or info.license
    pt = r.get("pubType")
    info.pub_types = ([t.strip() for t in pt.split(";") if t.strip()] if isinstance(pt, str)
                      else list(((r.get("pubTypeList") or {}).get("pubType")) or []))
    if not info.title:
        info.title = r.get("title")


def europepmc_batch(net: Net, infos: list[WorkInfo], chunk: int = 40) -> None:
    """Europe PMC data for many DOIs in a few requests (``DOI:"a" OR DOI:"b" ...``). Europe PMC can take up to a
    minute per request, so one request per reference made checks of long reference lists take many minutes."""
    by_doi: dict[str, list[WorkInfo]] = {}
    for i in infos:
        by_doi.setdefault(i.doi.lower(), []).append(i)
    dois = list(by_doi)
    for k in range(0, len(dois), chunk):
        part = dois[k:k + chunk]
        q = " OR ".join(f'DOI:"{d}"' for d in part)
        _st, data = net.get_json(EUROPEPMC, {"query": q, "format": "json", "resultType": "lite", "pageSize": 1000},
                                 purpose="open-access status / retraction (DOIs)")
        best: dict[str, dict] = {}
        for r in ((data or {}).get("resultList") or {}).get("result") or []:
            d = (r.get("doi") or "").lower()
            if d in by_doi and (d not in best or (r.get("pmcid") and not best[d].get("pmcid"))):
                best[d] = r
        for d, r in best.items():
            for info in by_doi[d]:
                _apply_epmc(info, r)


def pmc_oa_pdf(net: Net, pmcid: str, dest_dir: Path, info: WorkInfo | None = None) -> Path | None:
    """Download the latest version of an open-access article PDF from the PMC open-data bucket. With ``info``,
    its licence is filled in from the bucket's metadata for that version ("CC BY" -> "cc by")."""
    if not re.fullmatch(r"PMC[0-9]{1,12}", pmcid):
        return None
    status, body = net.get(PMC_OA_BUCKET, {"list-type": "2", "prefix": f"{pmcid}."}, purpose="list open-access files")
    if status != 200:
        return None
    # The same prefix also contains supplemental PDFs. Only the versioned article
    # basename denotes the main text (https://pmc.ncbi.nlm.nih.gov/tools/pmcaws/).
    ns = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
    try:
        keys = ET.fromstring(body).findall(".//s3:Contents/s3:Key", ns)
    except ET.ParseError:
        return None
    main = re.compile(rf"({pmcid}\.([0-9]+))/\1\.pdf")
    versions = [int(m[2]) for k in keys if (m := main.fullmatch(k.text or ""))]
    if not versions:
        return None
    version = f"{pmcid}.{max(versions)}"
    status, data = net.get(f"{PMC_OA_BUCKET}/{version}/{version}.pdf", purpose="download open-access PDF",
                           binary=True, cache=False, max_bytes=MAX_PDF_BYTES)
    if info is not None and status == 200 and data.startswith(b"%PDF"):
        info.license = pmc_oa_license(net, version) or info.license
    if status != 200 or not data.startswith(b"%PDF"):
        return None
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / f"{pmcid}.pdf"
    out.write_bytes(data)
    return out


def pmc_oa_license(net: Net, version: str) -> str | None:
    """Licence of one version ("PMC123.1") in the PMC open-data bucket, lower-case ("cc by", "cc0")."""
    if "." not in version:
        version += ".1"
    _st, meta = net.get_json(f"{PMC_OA_BUCKET}/metadata/{version}.json", purpose="licence of the open-access copy")
    return ((meta or {}).get("license_code") or "").strip().lower() or None


def search_open_articles(net: Net, terms: str) -> list[WorkInfo]:
    """Only explicit user keywords are sent. Never derive a query from the manuscript."""
    terms = terms.strip()
    doi = re.fullmatch(r'(?i)(?:https?://(?:dx\.)?doi\.org/|doi:\s*)?(10\.\d{4,9}/[^\s"<>?#]+)', terms)
    if doi:
        terms = f'DOI:"{doi[1]}"'
    status, data = net.get_json(
        EUROPEPMC, {"query": f"({terms}) AND OPEN_ACCESS:Y", "format": "json", "resultType": "lite", "pageSize": 10},
        purpose="manual Europe PMC keyword search", level=2, redact_query=True,
    )
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("resultList"), dict):
        raise ValueError("Europe PMC search unavailable")
    articles = {}
    for row in data["resultList"].get("result") or []:
        if not isinstance(row, dict) or row.get("hasPDF") == "N":
            continue
        if not re.fullmatch(r"PMC[0-9]{1,12}", str(row.get("pmcid"))):
            continue
        info = WorkInfo(doi=(row.get("doi") or "").lower())
        _apply_epmc(info, row)
        if info.open_access and not info.retracted:
            articles.setdefault(info.pmcid, info)
        if len(articles) == 3:
            break
    return list(articles.values())
