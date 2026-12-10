from contextlib import closing
import logging
from secrets import token_hex

from . import repository
from .agent_client import AgentError
from .agents import AddressRequired, process_complaint
from .repository import sirket

logger = logging.getLogger(__name__)


def initialize_jobs():
    with closing(sirket.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS complaint_jobs (
                tracking_no TEXT PRIMARY KEY,
                description TEXT NOT NULL,
                category TEXT NOT NULL,
                district TEXT NOT NULL,
                street TEXT NOT NULL,
                phone TEXT NOT NULL DEFAULT '',
                clarification TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'queued',
                log_after INTEGER NOT NULL DEFAULT 0
            )
        """)
        if "phone" not in {row["name"] for row in db.execute("PRAGMA table_info(complaint_jobs)")}:
            db.execute("ALTER TABLE complaint_jobs ADD COLUMN phone TEXT NOT NULL DEFAULT ''")
        db.execute("""
            UPDATE complaint_jobs SET status = 'queued', log_after = (
                SELECT COALESCE(MAX(id), 0) FROM agent_log WHERE attempt_id = tracking_no
            ) WHERE status = 'processing'
        """)


def enqueue(description, category, district, street, phone=""):
    tracking = f"YXM-{repository.local_now():%y%m}-{token_hex(12).upper()}"
    with closing(sirket.connect()) as db, db:
        db.execute("""
            INSERT INTO complaint_jobs (tracking_no, description, category, district, street, phone)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (tracking, description, category, district, street, phone))
    return tracking


def get_job(tracking):
    rows = sirket.query("SELECT * FROM complaint_jobs WHERE tracking_no = ?", (tracking,))
    return rows[0] if rows else None


def clarify(tracking, address):
    with closing(sirket.connect()) as db, db:
        result = db.execute("""
            UPDATE complaint_jobs SET status = 'queued', clarification = ?, log_after = (
                SELECT COALESCE(MAX(id), 0) FROM agent_log WHERE attempt_id = ?
            ) WHERE tracking_no = ? AND status = 'address_required'
        """, (address, tracking, tracking))
        return result.rowcount == 1


def claim_job():
    with closing(sirket.connect()) as db, db:
        next_job = db.execute("""
            SELECT tracking_no FROM complaint_jobs WHERE status = 'queued' ORDER BY rowid LIMIT 1
        """).fetchone()
        if next_job:
            row = db.execute("""
                UPDATE complaint_jobs SET status = 'processing'
                WHERE tracking_no = ? AND status = 'queued' RETURNING *
            """, (next_job["tracking_no"],)).fetchone()
            return dict(row) if row else None
    return None


def run_worker(stop):
    while not stop.is_set():
        try:
            job = claim_job()
            if job is None:
                stop.wait(0.3)
                continue

            try:
                process_complaint(job)
                continue
            except AddressRequired:
                status = "address_required"
            except AgentError:
                status = "failed"
            except Exception:
                logger.exception("Müraciəti emal etmək mümkün olmadı")
                status = "failed"

            with closing(sirket.connect()) as db, db:
                db.execute("""
                    UPDATE complaint_jobs SET status = ?, phone = CASE WHEN ? = 'failed' THEN '' ELSE phone END
                    WHERE tracking_no = ? AND status = 'processing'
                """, (status, status, job["tracking_no"]))
        except Exception:
            logger.exception("Müraciət növbəsinə qoşulmaq mümkün olmadı")
            stop.wait(1)
