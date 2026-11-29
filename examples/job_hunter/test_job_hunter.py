"""Offline tests: no network, no model, no browser.

    pytest examples/job_hunter/test_job_hunter.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from applier import classify, match_answer, pick_option  # noqa: E402
from llm import extract_json, strip_thinking  # noqa: E402
from matcher import fill_placeholders, prefilter  # noqa: E402
from sources import detect_ats, html_to_text  # noqa: E402
from store import Job, Store  # noqa: E402


def _job(**kw) -> Job:
    base = dict(source="greenhouse", external_id="x-1", title="Backend Engineer",
                company="Acme", location="Remote", url="", description="")
    base.update(kw)
    return Job(**base)


SEARCH = {
    "title_keywords": ["backend", "python"],
    "exclude_title": ["senior", "sr"],
    "exclude_description": ["security clearance"],
    "locations": ["remote", "india"],
}


# -- sources ---------------------------------------------------------------


def test_detect_ats():
    assert detect_ats("https://boards.greenhouse.io/stripe/jobs/123")[0] == "greenhouse"
    assert "token=123" in detect_ats("https://job-boards.greenhouse.io/stripe/jobs/123")[1]
    assert detect_ats("https://careers.acme.com/job?gh_jid=55")[0] == "greenhouse"
    ats, url = detect_ats("https://jobs.lever.co/plaid/abc-def")
    assert ats == "lever" and url.endswith("/abc-def/apply")
    assert detect_ats("https://www.linkedin.com/jobs/view/1")[0] == ""
    assert detect_ats("")[0] == ""


def test_html_to_text_double_escaped():
    raw = "&lt;p&gt;Hello &amp;amp; welcome&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Python&lt;/li&gt;"
    text = html_to_text(raw)
    assert "Hello & welcome" in text and "Python" in text and "<" not in text


# -- prefilter ---------------------------------------------------------------


def test_prefilter():
    assert prefilter(_job(), SEARCH)[0]
    assert not prefilter(_job(title="Senior Backend Engineer"), SEARCH)[0]
    assert not prefilter(_job(title="Sr. Python Dev"), SEARCH)[0]
    # "sr" must be a whole word: don't reject e.g. "SRE"-less titles containing "sr" inside
    assert prefilter(_job(title="Python Developer, Classroom"), SEARCH)[0]
    assert not prefilter(_job(title="Designer"), SEARCH)[0]
    assert not prefilter(_job(location="Berlin, Germany"), SEARCH)[0]
    assert prefilter(_job(location="Anywhere in the world"), SEARCH)[0]
    assert prefilter(_job(location="Bengaluru, India"), SEARCH)[0]
    assert not prefilter(_job(description="Requires security clearance"), SEARCH)[0]


# -- llm parsing ---------------------------------------------------------------


def test_extract_json():
    assert extract_json('<think>hmm {"no":1}</think> {"score": 80, "reason": "ok"}') == {
        "score": 80, "reason": "ok"}
    assert extract_json('```json\n{"a": {"b": 2}}\n```') == {"a": {"b": 2}}
    assert extract_json("no json here") is None
    assert strip_thinking("<think>x</think>Hi") == "Hi"


def test_fill_placeholders():
    j = _job(company="Acme", title="Backend Engineer")
    out = fill_placeholders("Join [Company Name] as [Position]. [Your Name] [Insert Detail]",
                            j, "Asha Rao")
    assert out == "Join Acme as Backend Engineer. Asha Rao "


# -- applier field logic ---------------------------------------------------------


def _f(label="", name="", id_="", type_="text", tag="input", question=""):
    return dict(label=label, name=name, id=id_, type=type_, tag=tag,
                question=question, options=[], required=True, role="", value="")


def test_classify():
    assert classify(_f("First Name *")) == "first_name"
    assert classify(_f("Last Name")) == "last_name"
    assert classify(_f("Full name", name="name")) == "full_name"
    assert classify(_f("Company name")) != "full_name"
    assert classify(_f("Email")) == "email"
    assert classify(_f("LinkedIn Profile")) == "linkedin"
    assert classify(_f("Resume/CV", type_="file")) == "resume"
    assert classify(_f("", id_="resume", type_="file")) == "resume"
    assert classify(_f("Cover Letter", type_="file")) == "cover_letter"
    assert classify(_f("Additional information", name="comments", tag="textarea")) \
        == "cover_letter_text"
    assert classify(_f("Gender", tag="select")) == "eeo"
    assert classify(_f("I agree to the privacy policy", type_="checkbox")) == "consent"
    assert classify(_f("Why do you want to work here?", tag="textarea")) == "custom"


def test_match_answer_longest_key_wins():
    answers = {"sponsorship": "No", "authorized to work": "Yes",
               "require sponsorship now or in the future": "Maybe"}
    assert match_answer("Are you legally authorized to work in India?", answers) == "Yes"
    assert match_answer("Will you require sponsorship now or in the future?",
                        answers) == "Maybe"
    assert match_answer("What is your favourite colour?", answers) is None


def test_pick_option():
    opts = ["Yes", "No", "I prefer not to say"]
    assert pick_option("yes", opts) == "Yes"
    assert pick_option("No", opts) == "No"
    assert pick_option("prefer not", opts) == "I prefer not to say"
    assert pick_option("Maybe", opts) is None


# -- store -------------------------------------------------------------------


def test_store_dedupe_and_caps(tmp_path):
    s = Store(tmp_path / "j.db")
    a = _job(external_id="1", ats="greenhouse")
    dup_other_source = _job(source="remotive", external_id="9")  # same company+title
    assert len(s.add_new([a, dup_other_source])) == 1
    assert s.add_new([a]) == []

    job = s.by_status("new")[0]
    s.update(job, status="matched", score=90)
    assert [j.key for j in s.ready_to_apply(include_dry_run=False)] == [a.key]
    s.update(job, status="applied")
    assert s.applied_today() == 1
    assert s.applied_to_company_recently("ACME") == 1
    assert s.ready_to_apply(include_dry_run=True) == []
    s.close()
