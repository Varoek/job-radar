#!/usr/bin/env python3
"""Generates the SYNTHETIC alert fixtures (layouts written from memory, not real mail).

Real, sanitised samples have "_real" in their file name. Replace a synthetic file
with a real one (scripts/sanitize_eml.py) as soon as that sender's alert arrives.
Run:  python tests/fixtures/make_synthetic.py
"""
from email.message import EmailMessage
from pathlib import Path

OUT = Path(__file__).parent / "emails"


def build(name, sender, subject, text, html, extra=None):
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "Test User <user@example.com>"
    msg["Subject"] = subject
    msg["Date"] = "Mon, 16 Nov 2026 01:00:00 +0000"
    msg["Message-ID"] = f"<{name}@fixture.local>"
    for k, v in (extra or {}).items():
        msg[k] = v
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    (OUT / f"{name}.eml").write_bytes(msg.as_bytes())


LI_JOBS = [
    ("4100000001", "Procurement Governance Manager", "PT Contoh Tambang", "Jakarta, Jakarta, Indonesia (On-site)"),
    ("4100000002", "Contract Manager", "Example Mining Services", "Perth, Western Australia, Australia (Hybrid)"),
    ("4100000003", "Head of Procurement Excellence", "Acme Energy Jaya Agung", "Jakarta, Indonesia"),
    ("4100000004", "Supply Chain Manager", "Sample Globe Pvt Ltd", "Singapore, Singapore"),
]

li_text = "Your job alert for W – procurement manager\n4 new jobs match your preferences.\n\n"
for jid, title, company, loc in LI_JOBS:
    li_text += (f"{title}\n{company}\n{loc}\nActively recruiting\n"
                f"View job: https://www.linkedin.com/comm/jobs/view/{jid}/?trackingId=abc&refId=def\n\n"
                "---------------------------------------------------------\n\n")
li_text += "See all jobs on LinkedIn: https://www.linkedin.com/comm/jobs/search?keywords=procurement\n"

li_html = "<html><body><table>"
for jid, title, company, loc in LI_JOBS:
    li_html += (f'<tr><td><a href="https://www.linkedin.com/comm/jobs/view/{jid}/?trackingId=abc">{title}</a>'
                f"<p>{company} · {loc}</p><p>Actively recruiting</p></td></tr>")
li_html += '</table><a href="https://www.linkedin.com/comm/psettings/email-unsubscribe">Unsubscribe</a></body></html>'

build("linkedin_job_alert_synthetic", "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>",
      "“W – procurement manager”: PT Contoh Tambang - Procurement Governance Manager and more",
      li_text, li_html, {"X-LinkedIn-Template": "email_job_alert_digest_01"})

# The same alert, forwarded BY HAND from a personal inbox (Gmail "Forward" button).
fwd_head = ("---------- Forwarded message ---------\nFrom: LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>\n"
            "Date: Mon, Nov 16, 2026 at 8:00 AM\nSubject: “V – cloud engineer”: 2 new jobs\nTo: <user@example.com>\n\n")
fwd_jobs = [("4200000001", "Cloud Infrastructure Engineer", "PT Awan Contoh", "Jakarta, Indonesia (Hybrid)"),
            ("4200000002", "IT Support Engineer", "Example Tech Pte Ltd", "Singapore (On-site)")]
fwd_text = fwd_head + "".join(
    f"{t}\n{c}\n{l}\nView job: https://www.linkedin.com/comm/jobs/view/{j}/?trackingId=x\n\n----------\n\n"
    for j, t, c, l in fwd_jobs)
fwd_html = ('<div dir="ltr"><div class="gmail_quote"><div>---------- Forwarded message ---------<br>From: <strong>LinkedIn Job Alerts</strong> '
            '&lt;jobalerts-noreply@linkedin.com&gt;<br>Subject: “V – cloud engineer”: 2 new jobs</div><table>'
            + "".join(f'<tr><td><a href="https://www.linkedin.com/comm/jobs/view/{j}/?trackingId=x">{t}</a><p>{c} · {l}</p></td></tr>'
                      for j, t, c, l in fwd_jobs) + "</table></div></div>")
build("linkedin_job_alert_forwarded_synthetic", "Test User <user@example.com>",
      "Fwd: “V – cloud engineer”: 2 new jobs", fwd_text, fwd_html)


def seek_card(href, title, company, location, salary="", bullets=(), posted=""):
    rows = f'<tr><td class="title-with-logo"><div>{title}</div></td></tr><tr><td>{company}</td></tr>'
    body = f"<div>{location}</div>" + (f"<div>{salary}</div>" if salary else "")
    if bullets:
        body += "<ul>" + "".join(f"<li>{b}</li>" for b in bullets) + "</ul>"
    if posted:
        body += f"<div>{posted}</div>"
    return f'<a style="display: block" href="{href}"><table>{rows}</table>{body}</a>'


seek_html = ("<html><body><div>Hi Test, here are new jobs for W – contract manager</div>"
             + seek_card("https://www.seek.com.au/job/81000001?tracking=abc", "Contracts Manager", "Example Mining Co",
                         "Perth WA", "$150,000 – $170,000 per year", ["Lead contract strategy", "FIFO or city based"], "Just posted")
             + seek_card("https://www.seek.com.au/job/81000002?tracking=abc", "Procurement Excellence Lead",
                         "Sample Energy Australia", "Brisbane QLD", "", [], "2d ago")
             + seek_card("https://www.seek.com.au/job/81000003?tracking=abc", "Supply Chain Manager", "Acme Logistics",
                         "Adelaide SA", "$120k – $140k p.a.")
             + '<a href="https://www.seek.com.au/settings/unsubscribe">Unsubscribe</a></body></html>')
build("seek_alert_synthetic", "SEEK <noreply@s.seek.com.au>", "3 new jobs for W – contract manager",
      "View these jobs on SEEK.", seek_html)

glints_html = ("<html><body><h1>Lowongan baru untukmu</h1>"
               '<a href="https://glints.com/id/opportunities/jobs/it-support-engineer/abc-123">IT Support Engineer</a>'
               '<a href="https://glints.com/id/opportunities/jobs/cloud-engineer/def-456">Cloud Engineer (AWS)</a>'
               '<a href="https://glints.com/id/opportunities/jobs/presales-engineer/ghi-789">Presales Engineer</a>'
               '<a href="https://glints.com/id/explore">Lihat semua lowongan</a>'
               '<a href="https://glints.com/unsubscribe?u=1">Berhenti berlangganan</a></body></html>')
build("glints_alert_synthetic", "Glints <no-reply@glints.com>", "V – it support: 3 lowongan baru",
      "Lowongan baru untukmu", glints_html)

# A LinkedIn job alert whose layout "changed": job-alert template, links present, nothing parseable.
broken_html = ("<html><body>" + "".join(
    f'<a href="https://www.linkedin.com/comm/redirect/{i}?x=1"><img src="https://static.licdn.com/a{i}.png" alt=""></a>'
    for i in range(5)) + "</body></html>")
build("linkedin_job_alert_broken_synthetic", "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>",
      "Your job alert for W – procurement manager", "Open LinkedIn to see your jobs.", broken_html,
      {"X-LinkedIn-Template": "email_job_alert_digest_01"})
print("synthetic fixtures written to", OUT)
