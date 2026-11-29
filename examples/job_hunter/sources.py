"""Job sources: public, documented feeds that allow automated reads.

- Greenhouse job boards  (boards-api.greenhouse.io)  -> auto-apply capable
- Lever postings         (api.lever.co)              -> auto-apply capable
- RemoteOK, Remotive     (public JSON feeds)         -> apply link only
- Adzuna                 (free API key)              -> apply link only

LinkedIn / Indeed are intentionally not scraped: their terms forbid it and
they ban accounts that automate.
"""

from __future__ import annotations

import html
import re
from typing import Callable, List
from urllib.parse import parse_qs, urlparse

import httpx

from store import Job

UA = "OpenJarvis-JobHunter/0.1 (+https://github.com/open-jarvis/OpenJarvis)"
TIMEOUT = 30.0

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t]+")


def html_to_text(raw: str) -> str:
    """Greenhouse returns HTML-escaped HTML; unescape twice, then strip tags."""
    text = html.unescape(html.unescape(raw or ""))
    text = re.sub(r"<(br|/p|/li|/h\d|/div)[^>]*>", "\n", text, flags=re.I)
    text = _TAG_RE.sub("", text)
    text = _WS_RE.sub(" ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def detect_ats(url: str) -> tuple[str, str]:
    """Return (ats, canonical_apply_url) for a posting URL, or ("", url).

    Recognises Greenhouse (hosted, new job-boards UI, and ?gh_jid= embeds)
    and Lever hosted postings.
    """
    if not url:
        return "", url
    p = urlparse(url)
    host = p.netloc.lower()
    parts = [s for s in p.path.split("/") if s]

    if host.endswith("greenhouse.io"):
        qs = parse_qs(p.query)
        if "embed" in parts and "for" in qs and "token" in qs:
            return "greenhouse", url
        if len(parts) >= 3 and parts[1] == "jobs":
            board, job_id = parts[0], parts[2]
            return "greenhouse", _gh_apply_url(board, job_id)
    qs = parse_qs(p.query)
    if "gh_jid" in qs:  # company site embedding a Greenhouse form
        return "greenhouse", url

    if host == "jobs.lever.co" and len(parts) >= 2:
        base = f"https://jobs.lever.co/{parts[0]}/{parts[1]}"
        return "lever", base + "/apply"

    return "", url


def _gh_apply_url(board: str, job_id: str) -> str:
    # The embed URL serves the bare application form even when the company
    # hosts its job pages on its own site.
    return (
        f"https://boards.greenhouse.io/embed/job_app?for={board}&token={job_id}"
    )


# -- individual sources -----------------------------------------------------


def fetch_greenhouse(client: httpx.Client, board: str) -> List[Job]:
    r = client.get(
        f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs",
        params={"content": "true"},
    )
    r.raise_for_status()
    company = board
    jobs = []
    for j in r.json().get("jobs", []):
        company = (j.get("company_name") or board)
        jobs.append(Job(
            source="greenhouse",
            external_id=f"{board}-{j['id']}",
            title=j.get("title", ""),
            company=company,
            location=(j.get("location") or {}).get("name", ""),
            url=j.get("absolute_url", ""),
            description=html_to_text(j.get("content", "")),
            apply_url=_gh_apply_url(board, str(j["id"])),
            ats="greenhouse",
        ))
    return jobs


def fetch_lever(client: httpx.Client, company: str) -> List[Job]:
    r = client.get(
        f"https://api.lever.co/v0/postings/{company}", params={"mode": "json"}
    )
    r.raise_for_status()
    jobs = []
    for j in r.json():
        cats = j.get("categories") or {}
        lists = "\n".join(
            f"{li.get('text', '')}:\n{html_to_text(li.get('content', ''))}"
            for li in j.get("lists", [])
        )
        hosted = j.get("hostedUrl", "")
        jobs.append(Job(
            source="lever",
            external_id=j["id"],
            title=j.get("text", ""),
            company=company,
            location=cats.get("location", "") or "",
            url=hosted,
            description=(j.get("descriptionPlain", "") + "\n\n" + lists).strip(),
            apply_url=j.get("applyUrl") or (hosted.rstrip("/") + "/apply"),
            ats="lever",
        ))
    return jobs


def fetch_remoteok(client: httpx.Client, _: str = "") -> List[Job]:
    r = client.get("https://remoteok.com/api")
    r.raise_for_status()
    jobs = []
    for j in r.json():
        if not isinstance(j, dict) or "id" not in j:
            continue  # first element is a legal notice
        url = j.get("apply_url") or j.get("url", "")
        ats, apply_url = detect_ats(url)
        jobs.append(Job(
            source="remoteok",
            external_id=str(j["id"]),
            title=j.get("position", ""),
            company=j.get("company", ""),
            location=j.get("location") or "Remote",
            url=j.get("url", ""),
            description=html_to_text(j.get("description", "")),
            apply_url=apply_url,
            ats=ats,
        ))
    return jobs


def fetch_remotive(client: httpx.Client, search: str = "") -> List[Job]:
    params = {"search": search} if search else {}
    r = client.get("https://remotive.com/api/remote-jobs", params=params)
    r.raise_for_status()
    jobs = []
    for j in r.json().get("jobs", []):
        ats, apply_url = detect_ats(j.get("url", ""))
        jobs.append(Job(
            source="remotive",
            external_id=str(j["id"]),
            title=j.get("title", ""),
            company=j.get("company_name", ""),
            location=j.get("candidate_required_location") or "Remote",
            url=j.get("url", ""),
            description=html_to_text(j.get("description", "")),
            apply_url=apply_url,
            ats=ats,
        ))
    return jobs


def fetch_adzuna(
    client: httpx.Client, what: str, *, app_id: str, app_key: str,
    country: str = "in", where: str = "", pages: int = 2,
) -> List[Job]:
    jobs = []
    for page in range(1, pages + 1):
        params = {
            "app_id": app_id, "app_key": app_key, "what": what,
            "results_per_page": 50, "content-type": "application/json",
        }
        if where:
            params["where"] = where
        r = client.get(
            f"https://api.adzuna.com/v1/api/jobs/{country}/search/{page}",
            params=params,
        )
        r.raise_for_status()
        results = r.json().get("results", [])
        for j in results:
            jobs.append(Job(
                source="adzuna",
                external_id=str(j["id"]),
                title=html_to_text(j.get("title", "")),
                company=(j.get("company") or {}).get("display_name", ""),
                location=(j.get("location") or {}).get("display_name", ""),
                url=j.get("redirect_url", ""),
                # Adzuna only returns a snippet; scoring is less precise.
                description=html_to_text(j.get("description", "")),
                apply_url=j.get("redirect_url", ""),
                ats="",
            ))
        if len(results) < 50:
            break
    return jobs


# -- aggregate --------------------------------------------------------------


def fetch_all(sources_cfg: dict, search_cfg: dict,
              log: Callable[[str], None] = print) -> List[Job]:
    jobs: List[Job] = []
    queries = search_cfg.get("queries") or search_cfg.get("title_keywords") or [""]

    def run(label: str, fn, *args, **kw):
        try:
            got = fn(client, *args, **kw)
            log(f"  {label}: {len(got)} jobs")
            jobs.extend(got)
        except Exception as exc:  # one bad source never stops the run
            log(f"  {label}: skipped ({type(exc).__name__}: {exc})")

    with httpx.Client(
        headers={"User-Agent": UA}, timeout=TIMEOUT, follow_redirects=True
    ) as client:
        for board in sources_cfg.get("greenhouse_boards", []):
            run(f"greenhouse/{board}", fetch_greenhouse, board)
        for company in sources_cfg.get("lever_companies", []):
            run(f"lever/{company}", fetch_lever, company)
        if sources_cfg.get("remoteok", False):
            run("remoteok", fetch_remoteok)
        if sources_cfg.get("remotive", False):
            for q in queries[:5]:
                run(f"remotive/{q or 'all'}", fetch_remotive, q)
        adz = sources_cfg.get("adzuna") or {}
        if adz.get("enabled") and adz.get("app_id") and adz.get("app_key"):
            for q in queries[:5]:
                run(f"adzuna/{q}", fetch_adzuna, q,
                    app_id=adz["app_id"], app_key=adz["app_key"],
                    country=adz.get("country", "in"),
                    where=adz.get("where", ""))
        elif adz.get("enabled"):
            log("  adzuna: skipped (set app_id and app_key in config)")
    return jobs
