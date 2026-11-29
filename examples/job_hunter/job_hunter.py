#!/usr/bin/env python3
"""Job Hunter: finds jobs matching your resume and applies for you.

Pipeline:  fetch -> pre-filter -> AI score vs resume -> cover letter -> apply

Usage:
    python examples/job_hunter/job_hunter.py init          # create config
    python examples/job_hunter/job_hunter.py check         # verify setup
    python examples/job_hunter/job_hunter.py run           # full pipeline
    python examples/job_hunter/job_hunter.py run --no-apply
    python examples/job_hunter/job_hunter.py status
    python examples/job_hunter/job_hunter.py review        # jobs needing you
    python examples/job_hunter/job_hunter.py apply <job>   # one job, by key
    python examples/job_hunter/job_hunter.py mark <job> applied

Real submissions only happen when [apply] auto_submit = true in the config.
"""

from __future__ import annotations

import argparse
import random
import shutil
import sys
import time
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from store import STATUSES, Job, Store  # noqa: E402

HOME = Path.home() / ".openjarvis" / "job_hunter"
DEFAULT_CONFIG = HOME / "config.toml"


def log(msg: str = "") -> None:
    print(msg, flush=True)


def load_config(path: Path) -> dict:
    if not path.exists():
        sys.exit(f"No config at {path}. Run:  python {Path(__file__).name} init")
    with open(path, "rb") as fh:
        cfg = tomllib.load(fh)
    prof = cfg.get("profile", {})
    for key in ("first_name", "last_name", "email", "resume_path"):
        if not prof.get(key):
            sys.exit(f"config [profile] is missing '{key}'")
    if prof.get("email") == "you@example.com":
        sys.exit(f"Edit {path} first: [profile] still has the example values.")
    return cfg


# -- commands ---------------------------------------------------------------


def cmd_init(args) -> None:
    target = Path(args.config)
    if target.exists() and not args.force:
        log(f"Config already exists: {target}  (use --force to overwrite)")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(HERE / "config.example.toml", target)
    log(f"Created {target}")
    log("Next: fill in [profile] (name, email, phone, resume_path), "
        "[search] keywords and locations, then run `check`.")


def cmd_check(args) -> None:
    cfg = load_config(Path(args.config))
    ok = True
    from matcher import load_resume

    try:
        text = load_resume(cfg["profile"]["resume_path"])
        log(f"[ok]   resume: {len(text)} characters extracted")
    except Exception as exc:
        ok = False
        log(f"[fail] resume: {exc}")

    from llm import LLM

    llm = LLM(cfg.get("llm", {}))
    try:
        reply = llm.ping()
        log(f"[ok]   model {llm.model}: replied {reply[:30]!r}")
    except Exception as exc:
        ok = False
        log(f"[fail] model {llm.model}: {exc}\n"
            "       Start Ollama (`ollama serve`) and `ollama pull "
            f"{llm.model}`")
    finally:
        llm.close()

    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            p.chromium.launch(headless=True).close()
        log("[ok]   playwright + chromium")
    except Exception as exc:
        ok = False
        log(f"[fail] playwright: {exc}\n"
            "       uv pip install playwright && playwright install chromium")

    mode = "LIVE (will submit)" if cfg.get("apply", {}).get("auto_submit") else \
        "DRY RUN (fills forms, never submits)"
    log(f"[info] apply mode: {mode}")
    sys.exit(0 if ok else 1)


def cmd_run(args) -> None:
    cfg = load_config(Path(args.config))
    from llm import LLM
    from matcher import (
        load_resume, prefilter, safe_filename, score_job, write_cover_letter,
    )
    from sources import fetch_all

    profile, search = cfg["profile"], cfg.get("search", {})
    apply_cfg = cfg.get("apply", {})
    min_score = int(apply_cfg.get("min_score", 75))
    resume = load_resume(profile.get("resume_text_path") or profile["resume_path"])
    store = Store(HOME / "jobs.db")
    letters_dir = HOME / "letters"
    letters_dir.mkdir(parents=True, exist_ok=True)
    llm = LLM(cfg.get("llm", {}))

    try:
        # 1. fetch
        log("Fetching jobs...")
        fetched = fetch_all(cfg.get("sources", {}), search, log=log)
        new = store.add_new(fetched)
        log(f"{len(fetched)} fetched, {len(new)} new\n")

        # 2. pre-filter + 3. score + 4. letters
        pending = store.by_status("new")
        passed = []
        for job in pending:
            ok, why = prefilter(job, search)
            if ok:
                passed.append(job)
            else:
                store.update(job, status="filtered", reason=why)
        log(f"Pre-filter: {len(passed)} of {len(pending)} worth scoring")

        cap = int(apply_cfg.get("max_score_per_run", 60))
        for i, job in enumerate(passed[:cap], 1):
            try:
                score, reason = score_job(llm, resume, job, profile, search)
            except Exception as exc:
                log(f"  [{i}/{min(cap, len(passed))}] scoring failed: {exc}")
                continue
            tag = "MATCH" if score >= min_score else "     "
            log(f"  [{i}/{min(cap, len(passed))}] {score:3d} {tag} "
                f"{job.title[:50]} @ {job.company}")
            if score < min_score:
                store.update(job, status="low_match", score=score, reason=reason)
                continue
            letter = write_cover_letter(llm, resume, job, profile)
            path = letters_dir / f"{safe_filename(job)}.txt"
            path.write_text(letter, encoding="utf-8")
            status = "matched" if job.ats else "manual"
            store.update(job, status=status, score=score, reason=reason,
                         cover_letter_path=str(path))
        if len(passed) > cap:
            log(f"  ({len(passed) - cap} more left for the next run)")

        # 5. apply
        if args.no_apply:
            log("\n--no-apply: skipping applications.")
        else:
            _apply_batch(cfg, store, llm, resume, args)
    finally:
        llm.close()
        _print_counts(store)
        store.close()


def _apply_batch(cfg: dict, store: Store, llm, resume: str, args) -> None:
    from applier import Applier

    apply_cfg = cfg.get("apply", {})
    live = bool(apply_cfg.get("auto_submit")) and not args.dry_run
    per_day = int(apply_cfg.get("max_per_day", 10))
    per_company = int(apply_cfg.get("max_per_company_per_month", 2))
    lo, hi = (apply_cfg.get("delay_seconds") or [30, 90])[:2]

    queue = store.ready_to_apply(include_dry_run=live)
    budget = per_day - store.applied_today() if live else per_day
    log(f"\nApplying ({'LIVE' if live else 'DRY RUN'}): {len(queue)} ready, "
        f"budget {max(budget, 0)} today")
    if not queue or budget <= 0:
        return

    with Applier(cfg, llm, resume, HOME, log=log) as applier:
        done = 0
        for job in queue:
            if done >= budget:
                break
            if live and store.applied_to_company_recently(job.company) >= per_company:
                log(f"  skip {job.company}: already {per_company} applications this month")
                continue
            letter = Path(job.cover_letter_path).read_text(encoding="utf-8")
            log(f"  -> {job.title[:50]} @ {job.company}  ({job.score})")
            res = applier.apply(job, letter, submit=live)
            store.update(job, status=res.status, notes=res.notes)
            log(f"     {res.status}: {res.notes}")
            if res.screenshot:
                log(f"     screenshot: {res.screenshot}")
            done += 1
            if live and res.status == "applied" and done < budget:
                time.sleep(random.uniform(float(lo), float(hi)))


def cmd_apply(args) -> None:
    cfg = load_config(Path(args.config))
    from applier import Applier
    from llm import LLM
    from matcher import load_resume

    store = Store(HOME / "jobs.db")
    job = store.get(args.job)
    if not job:
        sys.exit(f"No job matching '{args.job}'. See `status`.")
    if job.ats not in ("greenhouse", "lever"):
        sys.exit(f"{job.key} isn't a Greenhouse/Lever form. Apply at: {job.apply_url}")
    if not job.cover_letter_path:
        sys.exit("No cover letter for this job yet; it hasn't matched in a run.")
    submit = args.submit
    if submit and not cfg.get("apply", {}).get("auto_submit"):
        log("Note: --submit overrides auto_submit = false for this one job.")
    cfg.setdefault("apply", {})["headless"] = False
    resume = load_resume(cfg["profile"]["resume_path"])
    llm = LLM(cfg.get("llm", {}))
    try:
        with Applier(cfg, llm, resume, HOME, log=log) as applier:
            res = applier.apply(
                job, Path(job.cover_letter_path).read_text(encoding="utf-8"), submit
            )
        store.update(job, status=res.status, notes=res.notes)
        log(f"{res.status}: {res.notes}\nscreenshot: {res.screenshot}")
    finally:
        llm.close()
        store.close()


def cmd_status(args) -> None:
    store = Store(HOME / "jobs.db")
    _print_counts(store)
    rows = store.recent(args.limit)
    if rows:
        log(f"\n{'score':>5}  {'status':<12} {'job':<55} key")
        for r in rows:
            score = "" if r["score"] is None else str(r["score"])
            job = f"{r['title'][:32]} @ {r['company'][:20]}"
            log(f"{score:>5}  {r['status']:<12} {job:<55} {r['key']}")
    store.close()


def cmd_review(args) -> None:
    store = Store(HOME / "jobs.db")
    for status, header in (
        ("needs_review", "NEEDS YOU: Jarvis filled what it could, then stopped"),
        ("manual", "APPLY YOURSELF: not a Greenhouse/Lever form (letter is ready)"),
        ("dry_run", "DRY RUN: filled but not submitted (set auto_submit = true)"),
    ):
        jobs = store.by_status(status, order="score DESC")
        if not jobs:
            continue
        log(f"\n=== {header} ({len(jobs)}) ===")
        for j in jobs:
            log(f"\n[{j.score}] {j.title} @ {j.company}  ({j.location})")
            log(f"  key:    {j.key}")
            log(f"  apply:  {j.apply_url or j.url}")
            log(f"  letter: {j.cover_letter_path}")
            if j.notes:
                log(f"  why:    {j.notes}")
    log("\nAfter applying by hand:  job_hunter.py mark <key> applied")
    store.close()


def cmd_mark(args) -> None:
    store = Store(HOME / "jobs.db")
    job = store.get(args.job)
    if not job:
        sys.exit(f"No job matching '{args.job}'")
    store.update(job, status=args.status, notes="marked by hand")
    log(f"{job.key} -> {args.status}")
    store.close()


def _print_counts(store: Store) -> None:
    c = store.counts()
    if not c:
        log("No jobs tracked yet.")
        return
    order = [s for s in STATUSES if s in c]
    log("\nTotals: " + "  ".join(f"{s}={c[s]}" for s in order))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="create a config file to edit")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_init)

    sub.add_parser("check", help="verify resume, model and browser").set_defaults(
        fn=cmd_check)

    p = sub.add_parser("run", help="fetch, score, write letters, apply")
    p.add_argument("--no-apply", action="store_true", help="stop after scoring")
    p.add_argument("--dry-run", action="store_true",
                   help="fill forms but never submit, even if auto_submit = true")
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("apply", help="apply to one job (visible browser)")
    p.add_argument("job", help="job key or part of it (see `status`)")
    p.add_argument("--submit", action="store_true",
                   help="actually submit (default: fill only)")
    p.set_defaults(fn=cmd_apply)

    p = sub.add_parser("status", help="recent jobs and totals")
    p.add_argument("--limit", type=int, default=25)
    p.set_defaults(fn=cmd_status)

    sub.add_parser("review", help="jobs that need you").set_defaults(fn=cmd_review)

    p = sub.add_parser("mark", help="set a job's status by hand")
    p.add_argument("job")
    p.add_argument("status", choices=["applied", "low_match", "filtered", "matched"])
    p.set_defaults(fn=cmd_mark)

    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
