
import os
import sys
import json
import subprocess
import smtplib
import time
import urllib.request
import shutil
import re

from datetime import datetime, timezone, date
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from dotenv import load_dotenv

from paths import (
    CONFIG_FILE,
    ENV_FILE,
    DATABASE_FILE,
    RESULTS_FILE,
    APP_DIR
)


load_dotenv(ENV_FILE)


JOURNALS = [
    "Marketing Science",
    "Management Science",
    "Journal of Marketing Research",
    "Journal of Marketing",
    "Journal of Consumer Research",
    "Information Systems Research",
    "Production and Operations Management"
]

IJRM_NAME = "International Journal of Research in Marketing"


# --------------------------------------------------
# JSON HELPERS
# --------------------------------------------------

def load_json(filename):
    with open(filename, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(filename, data):
    with open(filename, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


# --------------------------------------------------
# DATE HELPERS
# --------------------------------------------------

def parse_status_date(date_string):
    if not date_string:
        return None

    formats = [
        "%d-%b-%Y",
        "%d-%B-%Y",
        "%Y-%m-%d"
    ]

    for date_format in formats:
        try:
            return datetime.strptime(
                date_string.strip(),
                date_format
            ).date()

        except ValueError:
            continue

    return None


def calculate_days_between(previous_date, new_date):
    previous = parse_status_date(previous_date)
    new = parse_status_date(new_date)

    if previous is None or new is None:
        return None

    return (new - previous).days



# --------------------------------------------------
# EMAIL NOTIFICATIONS
# --------------------------------------------------

def send_notification(
    manuscript,
    previous_status,
    new_status,
    previous_status_date,
    new_status_date
):
    gmail_address = os.getenv("GMAIL_ADDRESS")
    gmail_app_password = os.getenv("GMAIL_APP_PASSWORD")
    recipient_email = os.getenv("NOTIFICATION_EMAIL")

    if not all([
        gmail_address,
        gmail_app_password,
        recipient_email
    ]):
        print("Error: Missing email configuration.")
        return False

    submitted_date = manuscript.get("submitted_date")

    # Case 1: First observation — manuscript was submitted.
    if not previous_status:
        previous_status_date = submitted_date

        days_elapsed = calculate_days_between(
            submitted_date,
            new_status_date
        )

        if days_elapsed is not None:
            duration_text = (
                f"Submitted on {submitted_date}, "
                f"and after {days_elapsed} days from submission, "
                f"its status is now '{new_status}'"
            )
        else:
            duration_text = (
                f"Submitted on {submitted_date or 'Unavailable'}. "
                "The elapsed time since submission could not be calculated."
            )

    # Case 2: Existing manuscript changed status.
    else:
        days_elapsed = calculate_days_between(
            previous_status_date,
            new_status_date
        )

        previous_date_text = previous_status_date or "Unavailable"
        new_date_text = new_status_date or "Unavailable"

        if days_elapsed is not None:
            duration_text = (
                f"It took {days_elapsed} days, "
                f"from {previous_date_text} to {new_date_text}"
            )
        else:
            duration_text = (
                "The elapsed time could not be calculated "
                "because one or both status dates are unavailable"
            )

    journal_name = manuscript["journal"]

    subject = (
        f"Manuscript Status Update: {manuscript['title']}"
    )

    body = f"""Hello,

This paper titled '{manuscript['title']}' in the journal '{journal_name}' has changed its status to '{new_status}'.

{duration_text}.

Manuscript ID: {manuscript['manuscript_id']}

Best,
Manuscript Monitor Agent
"""

    msg = MIMEMultipart()
    msg["From"] = gmail_address
    msg["To"] = recipient_email
    msg["Subject"] = subject

    msg.attach(MIMEText(body, "plain"))

    server = None

    try:
        server = smtplib.SMTP(
            "smtp.gmail.com",
            587,
            timeout=30
        )

        server.starttls()
        server.login(gmail_address, gmail_app_password)

        server.sendmail(
            gmail_address,
            recipient_email,
            msg.as_string()
        )

        print("Email sent successfully!")
        return True

    except Exception as e:
        print(
            f"Email failed: {type(e).__name__}: {e}"
        )
        return False

    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:
                pass



# --------------------------------------------------
# WEEKLY MANUSCRIPT SUMMARY
# --------------------------------------------------

COMPLETED_STATUSES = {
    "reject",
    "reject & resubmit",
    "reject and resubmit",
    "accept",
    "conditional accept",
    "conditionally accept",
    "unconditional accept",
    "ed desk reject",
    "straight reject",
    "eic desk reject",
    "immediate reject",
    "withdrawn",
    "completed - accept",
}

WEEKLY_STATE_FILE = os.path.join(
    os.path.dirname(DATABASE_FILE),
    "weekly_summary_last_sent.txt"
)


def get_latest_manuscript_versions(manuscripts):
    """
    Keep only the newest revision of each manuscript.

    Examples:
        MKSC-22-0442       -> revision 0
        MKSC-22-0442.R1    -> revision 1
        MKSC-22-0442.R2    -> revision 2

    Grouping is done separately by journal.
    """

    latest = {}

    for manuscript in manuscripts:

        manuscript_id = (
            manuscript.get("manuscript_id") or ""
        ).strip()

        journal = manuscript.get("journal", "")

        if not manuscript_id:
            continue

        match = re.match(
            r"^(?P<base>.+?)(?:\.R(?P<revision>\d+))?$",
            manuscript_id,
            flags=re.IGNORECASE
        )

        if match:
            base_id = match.group("base")
            revision = int(match.group("revision") or 0)
        else:
            base_id = manuscript_id
            revision = 0

        key = (journal, base_id)

        if key not in latest:
            latest[key] = (revision, manuscript)
            continue

        current_revision, current_manuscript = latest[key]

        if revision > current_revision:
            latest[key] = (revision, manuscript)

        elif revision == current_revision:

            # If duplicate records exist for the same version,
            # retain the one checked most recently.
            if (
                manuscript.get("last_checked", "")
                > current_manuscript.get("last_checked", "")
            ):
                latest[key] = (revision, manuscript)

    return [
        manuscript
        for revision, manuscript in latest.values()
    ]


def get_active_manuscripts(manuscripts):

    # First retain only the newest revision.
    latest_manuscripts = get_latest_manuscript_versions(
        manuscripts
    )

    # Then remove completed manuscripts.
    active_manuscripts = []

    for manuscript in latest_manuscripts:

        status = manuscript.get("status", "")

        normalized_status = " ".join(
            status.lower().split()
        )

        if normalized_status in COMPLETED_STATUSES:
            continue

        active_manuscripts.append(manuscript)

    return active_manuscripts


def build_weekly_summary(manuscripts):

    today = datetime.now().astimezone().date()

    active = get_active_manuscripts(manuscripts)

    missing_dates = sum(
        1 for m in active
        if not parse_status_date(m.get("submitted_date"))
    )

    lines = [
        "WEEKLY MANUSCRIPT STATUS SUMMARY",
        "=" * 65,
        f"Report date: {today.strftime('%d %B %Y')}",
        "",
        f"Total manuscripts tracked: {len(manuscripts)}",
        f"Active manuscripts: {len(active)}",
        f"Missing submission dates: {missing_dates}",
        "",
        "=" * 65,
        "ACTIVE MANUSCRIPTS",
        "=" * 65,
    ]

    if not active:
        lines.append("No active manuscripts found.")

    for i, manuscript in enumerate(active, start=1):

        title = " ".join(
            manuscript.get("title", "").split()
        )

        submitted_date = manuscript.get("submitted_date", "")
        parsed_date = parse_status_date(submitted_date)

        if parsed_date:
            days_since = (today - parsed_date).days
            submitted_display = parsed_date.strftime("%d %b %Y")
            age_display = f"{days_since} days"
        else:
            submitted_display = "Unavailable"
            age_display = "Unavailable"

        last_checked = manuscript.get("last_checked", "")

        if last_checked:
            try:
                checked = datetime.fromisoformat(last_checked)

                if checked.tzinfo:
                    checked = checked.astimezone(timezone.utc)

                checked_display = checked.strftime(
                    "%d %b %Y, %H:%M UTC"
                )

            except ValueError:
                checked_display = last_checked
        else:
            checked_display = "Unavailable"

        lines.extend([
            "",
            f"{i}. {title}",
            f"   Journal: {manuscript.get('journal', 'Unknown')}",
            f"   Manuscript ID: {manuscript.get('manuscript_id', 'Unknown')}",
            f"   Status: {manuscript.get('status', 'Unknown')}",
            f"   Submitted: {submitted_display}",
            f"   Days since submission: {age_display}",
            f"   Last checked: {checked_display}",
            "-" * 65,
        ])

    lines.extend([
        "",
        "This is an automatically generated weekly report."
    ])

    return "\n".join(lines), active, missing_dates


def send_weekly_summary(force=False, mark_sent=True):

    now = datetime.now().astimezone()
    today = now.date()

    # Normally, only send on Monday at or after 10 AM.
    if not force:
        if now.weekday() != 0 or now.hour < 10:
            return

    # Prevent duplicate emails during the same week.
    week_key = now.strftime("%G-W%V")

    if os.path.exists(WEEKLY_STATE_FILE):
        with open(WEEKLY_STATE_FILE, "r") as f:
            last_sent = f.read().strip()

        if last_sent == week_key and not force:
            print("Weekly summary already sent this week.")
            return

    manuscripts = load_json(DATABASE_FILE)

    if not isinstance(manuscripts, list):
        raise ValueError("Manuscript database must be a JSON list.")

    body, active, missing_dates = build_weekly_summary(manuscripts)

    gmail_address = os.getenv("GMAIL_ADDRESS")
    gmail_password = os.getenv("GMAIL_APP_PASSWORD")
    recipient = os.getenv("NOTIFICATION_EMAIL")

    if not all([gmail_address, gmail_password, recipient]):
        raise ValueError("Missing Gmail configuration in .env")

    subject = (
        f"Weekly Manuscript Summary - "
        f"{today.strftime('%d %b %Y')} "
        f"({len(active)} active)"
    )

    message = MIMEMultipart()
    message["From"] = gmail_address
    message["To"] = recipient
    message["Subject"] = subject

    message.attach(MIMEText(body, "plain", "utf-8"))

    print("\nSending weekly manuscript summary...")

    with smtplib.SMTP(
        "smtp.gmail.com", 587, timeout=30
    ) as server:

        server.starttls()
        server.login(gmail_address, gmail_password)

        server.sendmail(
            gmail_address,
            recipient,
            message.as_string()
        )

    # Record successful delivery only.
    if mark_sent:
        with open(WEEKLY_STATE_FILE, "w") as f:
            f.write(week_key)

    print("Weekly summary email sent successfully.")
    print(f"Active manuscripts: {len(active)}")
    print(f"Missing submission dates: {missing_dates}")



# --------------------------------------------------
# VALIDATE SCRAPER RESULTS
# --------------------------------------------------

def validate_journal_results(journal_results, journal):

    if not isinstance(journal_results, list):
        raise ValueError(
            f"Invalid browser results for {journal}."
        )

    if not journal_results:
        raise ValueError(
            f"No manuscripts retrieved for {journal}."
        )

    for item in journal_results:

        if not isinstance(item, dict):
            raise ValueError(
                f"Invalid record returned by {journal}."
            )

        if not all([
            item.get("manuscript_id"),
            item.get("title"),
            item.get("status")
        ]):
            raise ValueError(
                f"Incomplete manuscript record from {journal}."
            )

        if item.get("journal") != journal:
            raise ValueError(
                f"Journal mismatch in browser results for "
                f"{journal}."
            )


# --------------------------------------------------
# RUN ONE SCRAPER INDEPENDENTLY
# --------------------------------------------------

def run_one_scraper(journal, command):
    """
    Run one journal scraper independently.

    A failure in this scraper does not stop other journals.

    The shared results file is removed before each run
    to prevent accidentally loading stale results.
    """

    print(f"\n{'=' * 60}")
    print(f"Checking {journal}...")
    print(f"{'=' * 60}")

    # Remove previous scraper output to avoid stale results.
    try:
        if os.path.exists(RESULTS_FILE):
            os.remove(RESULTS_FILE)

    except Exception as e:
        print(
            f"Could not clear previous results for "
            f"{journal}: {e}"
        )
        return None

    try:
        result = subprocess.run(
            command,
            cwd=str(APP_DIR.parent),
            check=False
        )

        if result.returncode != 0:
            print(
                f"FAILED: {journal} scraper exited "
                f"with return code {result.returncode}."
            )
            return None

        if not os.path.exists(RESULTS_FILE):
            print(
                f"FAILED: {journal} scraper did not "
                f"produce a results file."
            )
            return None

        journal_results = load_json(RESULTS_FILE)

        validate_journal_results(
            journal_results,
            journal
        )

        print(
            f"SUCCESS: Retrieved "
            f"{len(journal_results)} manuscripts "
            f"from {journal}."
        )

        return journal_results

    except Exception as e:
        print(
            f"FAILED: {journal}: "
            f"{type(e).__name__}: {e}"
        )
        return None


# --------------------------------------------------
# RETRIEVE ALL JOURNAL RESULTS
# --------------------------------------------------

def retrieve_all_browser_results():
    """
    Run all seven ScholarOne scrapers and the IJRM scraper.

    Each scraper is independent.

    If one scraper fails, the remaining scrapers
    continue running.

    Only successfully retrieved results are returned.
    """

    all_manuscripts = []

    successful_journals = []
    failed_journals = []

    # ----------------------------------------------
    # Seven ScholarOne journals
    # ----------------------------------------------

    for journal in JOURNALS:

        command = [
            sys.executable,
            str(APP_DIR / "fetch_browser_results.py"),
            journal
        ]

        journal_results = run_one_scraper(
            journal,
            command
        )

        if journal_results is None:
            failed_journals.append(journal)
            continue

        successful_journals.append(journal)
        all_manuscripts.extend(journal_results)

    # ----------------------------------------------
    # IJRM Editorial Manager
    # ----------------------------------------------

    print(f"\n{'=' * 60}")
    print(f"Checking {IJRM_NAME}...")
    print(f"{'=' * 60}")

    ijrm_command = [
        sys.executable,
        str(APP_DIR / "fetch_ijrm_results.py")
    ]

    ijrm_results = run_one_scraper(
        IJRM_NAME,
        ijrm_command
    )

    if ijrm_results is None:
        failed_journals.append(IJRM_NAME)

    else:
        successful_journals.append(IJRM_NAME)
        all_manuscripts.extend(ijrm_results)

    # ----------------------------------------------
    # Summary
    # ----------------------------------------------

    print("\n" + "=" * 60)
    print("SCRAPING SUMMARY")
    print("=" * 60)

    print(
        f"Successful journals: "
        f"{len(successful_journals)}"
    )

    for journal in successful_journals:
        print(f"  SUCCESS: {journal}")

    print(
        f"\nFailed journals: "
        f"{len(failed_journals)}"
    )

    for journal in failed_journals:
        print(f"  FAILED: {journal}")

    print(
        f"\nTotal manuscripts retrieved: "
        f"{len(all_manuscripts)}"
    )

    return all_manuscripts, failed_journals


# --------------------------------------------------
# PROCESS RESULTS AND UPDATE DATABASE
# --------------------------------------------------

def process_browser_results():

    config = load_json(CONFIG_FILE)

    notifications_enabled = config.get(
        "notification_enabled",
        True
    )

    print("\nStarting manuscript monitoring...")

    # Retrieve each journal independently.
    new_manuscripts, failed_journals = (
        retrieve_all_browser_results()
    )

    # If every scraper failed, do not touch the database.
    if not new_manuscripts:

        print(
            "\nNo successful scraper results were retrieved."
        )

        print(
            "Database was not modified."
        )

        return

    print(
        f"\nProcessing {len(new_manuscripts)} "
        f"retrieved manuscripts..."
    )

    manuscripts = load_json(DATABASE_FILE)

    if not isinstance(manuscripts, list):
        raise ValueError(
            "Manuscript database must be a JSON list."
        )

    if not all(isinstance(m, dict) for m in manuscripts):
        raise ValueError(
            "Database contains invalid manuscript records."
        )

    # Preserve compatibility with the existing MS database.
    for manuscript in manuscripts:
        if not manuscript.get("journal"):
            manuscript["journal"] = "Marketing Science"

    # ----------------------------------------------
    # Identify existing records
    # ----------------------------------------------

    existing = {}
    record_indices = {}

    for index, manuscript in enumerate(manuscripts):

        key = (
            manuscript["journal"],
            manuscript["manuscript_id"]
        )

        if key in existing:
            raise ValueError(
                f"Duplicate database record: {key}"
            )

        existing[key] = manuscript
        record_indices[key] = index

    now = datetime.now(timezone.utc).isoformat()

    # ----------------------------------------------
    # Process retrieved manuscripts
    # ----------------------------------------------

    for item in new_manuscripts:

        journal = item["journal"]
        manuscript_id = item["manuscript_id"]
        title = item["title"]
        new_status = item["status"]
        new_status_date = item.get("status_date") or ""
        submitted_date = item.get("submitted_date") or ""

        key = (journal, manuscript_id)

        # ------------------------------------------
        # First time seeing a manuscript
        # ------------------------------------------

        if key not in existing:

            new_record = {
                "journal": journal,
                "manuscript_id": manuscript_id,
                "title": title,
                "status": new_status,
                "status_date": new_status_date,
		"submitted_date": submitted_date,
                "last_checked": now,
                "status_history": [
                    {
                        "status": new_status,
                        "status_date": new_status_date,
                        "timestamp": now
                    }
                ]
            }

            manuscripts.append(new_record)

            existing[key] = new_record
            record_indices[key] = len(manuscripts) - 1

            print(
                f"New manuscript recorded: "
                f"[{journal}] {manuscript_id}"
            )

            continue

        manuscript = existing[key]

        previous_status = manuscript["status"]
        previous_status_date = (
            manuscript.get("status_date") or ""
        )

        # ------------------------------------------
        # No status change
        # ------------------------------------------

        if previous_status == new_status:

            manuscript["title"] = title
            manuscript["status_date"] = new_status_date

            if submitted_date:
                manuscript["submitted_date"] = submitted_date

            manuscript["last_checked"] = now

            print(
                f"No status change: "
                f"[{journal}] {manuscript_id}"
            )

            continue

        # ------------------------------------------
        # Status change detected
        # ------------------------------------------

        print(
            f"\nSTATUS CHANGE DETECTED: [{journal}] "
            f"{manuscript_id}"
        )

        print(
            f"  {previous_status} -> {new_status}"
        )

        updated_record = dict(manuscript)

        updated_record["journal"] = journal
        updated_record["title"] = title
        updated_record["status"] = new_status
        updated_record["status_date"] = new_status_date
        updated_record["submitted_date"] = (
            submitted_date
            or manuscript.get("submitted_date", "")
        )
        updated_record["last_checked"] = now

        updated_record["status_history"] = list(
            manuscript.get("status_history", [])
        )

        updated_record["status_history"].append({
            "status": new_status,
            "status_date": new_status_date,
            "timestamp": now
        })

        # ------------------------------------------
        # Notifications disabled
        # ------------------------------------------

        if not notifications_enabled:

            index = record_indices[key]

            manuscripts[index] = updated_record
            existing[key] = updated_record

            print(
                "Notification disabled. "
                "Status updated without email."
            )

            continue

        # ------------------------------------------
        # Send email before updating database
        # ------------------------------------------

        email_sent = send_notification(
            updated_record,
            previous_status,
            new_status,
            previous_status_date,
            new_status_date
        )

        if email_sent:

            index = record_indices[key]

            manuscripts[index] = updated_record
            existing[key] = updated_record

            print(
                f"Status updated: "
                f"[{journal}] {manuscript_id}"
            )

        else:

            print(
                "Status not updated. Notification will be "
                f"retried on the next check: "
                f"[{journal}] {manuscript_id}"
            )

    # ----------------------------------------------
    # Save database
    # ----------------------------------------------

    save_json(DATABASE_FILE, manuscripts)

    print("\n" + "=" * 60)
    print("MONITORING SUMMARY")
    print("=" * 60)

    print("Manuscript database saved.")
    print("Monitoring completed.")

    if failed_journals:

        print("\nWARNING: Some journals failed:")

        for journal in failed_journals:
            print(f"  - {journal}")

        print(
            "\nSuccessfully retrieved journals were "
            "still processed."
        )

    else:
        print("\nAll eight journals completed successfully.")


# --------------------------------------------------
# ENSURE OPENCLAW BROWSER IS RUNNING
# --------------------------------------------------

def ensure_openclaw_browser():
    """Ensure the OpenClaw browser is running before monitoring."""

    cdp_url = "http://127.0.0.1:18800/json/version"

    def browser_is_available():
        try:
            with urllib.request.urlopen(
                cdp_url,
                timeout=3
            ):
                return True

        except Exception:
            return False

    # Check whether OpenClaw browser is already running.
    if browser_is_available():
        print("OpenClaw browser is already running.")
        return

    print("OpenClaw browser is not running. Starting it...")

    # Find OpenClaw CLI.
    openclaw_path = shutil.which("openclaw")

    if not openclaw_path:
        raise RuntimeError(
            "OpenClaw CLI not found. Install OpenClaw "
            "and make sure it is available in PATH."
        )

    try:
        result = subprocess.run(
            [
                openclaw_path,
                "browser",
                "--browser-profile",
                "openclaw",
                "start"
            ],
            capture_output=True,
            text=True,
            timeout=30
        )

        if result.returncode != 0:
            print(
                "OpenClaw startup command returned an error:"
            )
            print(result.stderr or result.stdout)

    except subprocess.TimeoutExpired:
        print(
            "Browser startup command timed out. "
            "Checking connection..."
        )

    # Wait up to 60 seconds for browser availability.
    for _ in range(60):

        if browser_is_available():
            print("OpenClaw browser started successfully.")
            return

        time.sleep(1)

    raise RuntimeError(
        "Could not start OpenClaw browser. Check that "
        "OpenClaw is installed, configured, and its "
        "gateway is running."
    )


# --------------------------------------------------
# MAIN
# --------------------------------------------------

def main():

    # Allow testing the weekly email without running browser monitoring.
    if "--test-weekly-email" in sys.argv:
        send_weekly_summary(
            force=True,
            mark_sent=False
        )
        return

    try:
        ensure_openclaw_browser()
        process_browser_results()

    finally:
        # Run the weekly report after monitoring.
        # If monitoring fails, still attempt the weekly email.
        try:
            send_weekly_summary()

        except Exception as e:
            print(
                f"Weekly summary failed: "
                f"{type(e).__name__}: {e}"
            )


if __name__ == "__main__":
    main()
