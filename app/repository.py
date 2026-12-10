from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from time import perf_counter

data_root = Path(__file__).resolve().parents[1] / "yenisehar-data-main"
sys.path.insert(0, str(data_root))
from yenisehar_data import sirket


def addresses():
    return sirket.query("""
        SELECT s.id, s.ad, s.rayon_id, d.ad AS rayon
        FROM streets s JOIN districts d ON d.id = s.rayon_id
        ORDER BY d.ad, s.ad
    """)


def local_now():
    return datetime.now(timezone(timedelta(hours=4))).replace(tzinfo=None)


def initialize_agent_log():
    with closing(sirket.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS agent_log (
                id INTEGER PRIMARY KEY,
                attempt_id TEXT NOT NULL,
                complaint_id INTEGER REFERENCES complaints(id),
                created_at TEXT NOT NULL,
                agent TEXT NOT NULL,
                decision TEXT NOT NULL CHECK (json_valid(decision)),
                duration_seconds REAL
            )
        """)
        if "duration_seconds" not in {row["name"] for row in db.execute("PRAGMA table_info(agent_log)")}:
            db.execute("ALTER TABLE agent_log ADD COLUMN duration_seconds REAL")
        db.execute("CREATE INDEX IF NOT EXISTS agent_log_attempt ON agent_log(attempt_id)")
        db.execute("CREATE INDEX IF NOT EXISTS agent_log_complaint ON agent_log(complaint_id)")


def write_agent_log(attempt_id, agent, decision, duration_seconds):
    with closing(sirket.connect()) as db, db:
        insert_log(db, attempt_id, agent, decision, duration_seconds)


def insert_log(db, attempt_id, agent, decision, duration_seconds, complaint_id=None):
    db.execute("""
        INSERT INTO agent_log (attempt_id, complaint_id, created_at, agent, decision, duration_seconds)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (attempt_id, complaint_id, local_now().isoformat(timespec="seconds"), agent,
          json.dumps(decision, ensure_ascii=False), duration_seconds))


def agent_journal(*, tracking=None, complaint_id=None, after=0):
    match = "attempt_id = ?" if tracking is not None else "complaint_id = ?"
    rows = sirket.query(f"""
        SELECT agent, decision, created_at, duration_seconds
        FROM agent_log WHERE {match} AND id > ? ORDER BY id
    """, (tracking if tracking is not None else complaint_id, after))
    for row in rows:
        row["decision"] = json.loads(row["decision"])
    return rows


class StaleComplaint(Exception):
    pass


def create_complaint(tracking, category, department, department_name, urgency, street,
                     description, plan, duplicate_id, reply, started, *, citizen_id=None):
    now = local_now()
    created_at = now.isoformat(timespec="minutes")
    sla = sirket.sla_hours(department, urgency)
    deadline = (now + timedelta(hours=sla)).isoformat(timespec="minutes")
    employee_id = None
    primary = None
    with closing(sirket.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if plan and not plan["baslama"] <= created_at <= plan["bitme"]:
            raise StaleComplaint("Planlı işin vaxtı dəyişdi.")
        if duplicate_id is not None:
            primary = db.execute("""
                SELECT tracking_no, assigned_employee_id, urgency, deadline
                FROM complaints
                WHERE id = ? AND status NOT IN ('Bağlandı', 'Birləşdirildi')
                  AND street_id = ? AND category = ?
            """, (duplicate_id, street["id"], category)).fetchone()
            if not primary:
                raise StaleComplaint("Əsas müraciətin statusu dəyişdi.")
            employee_id = primary["assigned_employee_id"]
            status = "Birləşdirildi"
        elif plan and urgency != "yüksək":
            status = "Gözləmədə"
        else:
            employee = sirket.pick_employee(department, street["rayon_id"])
            employee_id = employee["id"] if employee else None
            status = "Təyin edildi" if employee_id else "Yeni"

        result = db.execute("""
            INSERT INTO complaints (
                tracking_no, created_at, citizen_id, channel, district_id, street_id, text, category,
                department_id, urgency, sla_hours, deadline, assigned_employee_id,
                status, duplicate_of, planned_work_id, reopened
            ) VALUES (?, ?, ?, 'veb', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
        """, (tracking, created_at, citizen_id, street["rayon_id"], street["id"], description,
              category, department, urgency, sla, deadline, employee_id,
              status, duplicate_id, plan["id"] if plan else None))
        complaint_id = result.lastrowid
        db.execute("""
            INSERT INTO complaint_events (complaint_id, ts, status, qeyd)
            VALUES (?, ?, 'Yeni', 'Veb formadan qəbul edildi')
        """, (complaint_id, created_at))
        if status != "Yeni":
            db.execute("""
                INSERT INTO complaint_events (complaint_id, ts, status, employee_id, qeyd)
                VALUES (?, ?, ?, ?, 'Agent qərarı tətbiq edildi')
            """, (complaint_id, created_at, status, employee_id))

        ranks = {"aşağı": 0, "orta": 1, "yüksək": 2}
        escalated = bool(primary and ranks[urgency] > ranks.get(primary["urgency"], -1))
        if escalated:
            earlier_deadline = min(primary["deadline"] or deadline, deadline)
            db.execute("""
                UPDATE complaints SET urgency = ?, sla_hours = ?, deadline = ? WHERE id = ?
            """, (urgency, sla, earlier_deadline, duplicate_id))

        official_reply = reply.format_map({
            "ad": "vətəndaş",
            "nomre": tracking,
            "sobe": department_name,
            "muddet": f"{sla} saat",
            "link": f"/izle/{tracking}",
            "is": plan["nov"] if plan else "",
            "bitme": datetime.fromisoformat(plan["bitme"]).strftime("%d.%m.%Y, %H:%M") if plan else "",
            "esas_nomre": primary["tracking_no"] if primary else "",
        })
        db.execute("UPDATE agent_log SET complaint_id = ? WHERE attempt_id = ?", (complaint_id, tracking))
        facts = [department_name, f"SLA: {sla} saat"]
        if employee_id:
            assignee = db.execute("SELECT ad_soyad FROM employees WHERE id = ?", (employee_id,)).fetchone()
            if assignee:
                facts.append(assignee["ad_soyad"])
        insert_log(db, tracking, "teyinat", {
            "employee_id": employee_id, "department_id": department, "sla_hours": sla,
            "deadline": deadline, "status": status, "duplicate_of": duplicate_id,
            "primary_escalated": escalated, "reply": official_reply,
            "reason": "İcra müddəti şöbəyə və yekun təcililiyə görə hesablandı.",
            "facts": facts,
        }, perf_counter() - started, complaint_id)
        db.execute("""
            UPDATE complaint_jobs SET status = 'complete', phone = '' WHERE tracking_no = ?
        """, (tracking,))


def receipt(tracking):
    rows = sirket.query("""
        SELECT c.id, c.tracking_no, c.status, c.urgency, c.deadline,
               d.ad AS department, e.ad_soyad AS employee, s.ad AS street, k.ad AS category,
               json_extract(a.decision, '$.reply') AS reply
        FROM complaints c
        LEFT JOIN departments d ON d.id = c.department_id
        LEFT JOIN employees e ON e.id = c.assigned_employee_id
        LEFT JOIN streets s ON s.id = c.street_id
        LEFT JOIN categories k ON k.kod = c.category
        LEFT JOIN agent_log a ON a.complaint_id = c.id AND a.agent = 'teyinat'
        WHERE c.tracking_no = ? ORDER BY a.id DESC LIMIT 1
    """, (tracking,))
    return rows[0] if rows else None


def open_complaints(department_id):
    return sirket.query("""
        SELECT c.tracking_no, c.status, c.urgency, c.deadline,
               categories.ad AS category, d.ad AS department, s.ad AS street,
               (SELECT json_array_length(a.decision, '$.findings')
                FROM agent_log a WHERE a.complaint_id = c.id AND a.agent = 'analiz'
                ORDER BY a.id DESC LIMIT 1) AS analysis_count
        FROM complaints c
        LEFT JOIN categories ON categories.kod = c.category
        LEFT JOIN departments d ON d.id = c.department_id
        LEFT JOIN streets s ON s.id = c.street_id
        WHERE c.status NOT IN ('Bağlandı', 'Birləşdirildi')
          AND (? IS NULL OR c.department_id = ?)
        ORDER BY c.deadline IS NULL, c.deadline, c.id
    """, (department_id, department_id))


def merged_with_analysis(department_id):
    return sirket.query("""
        SELECT c.tracking_no, k.ad AS category, d.ad AS department, s.ad AS street,
               json_array_length(a.decision, '$.findings') AS analysis_count
        FROM complaints c
        JOIN agent_log a ON a.id = (
            SELECT id FROM agent_log WHERE complaint_id = c.id AND agent = 'analiz' ORDER BY id DESC LIMIT 1
        )
        LEFT JOIN categories k ON k.kod = c.category
        LEFT JOIN departments d ON d.id = c.department_id
        LEFT JOIN streets s ON s.id = c.street_id
        WHERE c.status = 'Birləşdirildi' AND (? IS NULL OR c.department_id = ?)
        ORDER BY c.created_at DESC, c.id DESC
    """, (department_id, department_id))
