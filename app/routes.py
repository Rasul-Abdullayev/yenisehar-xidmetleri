from datetime import datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from . import jobs, repository
from .analysis import normalize_phone
from .repository import sirket
from .staff_auth import require_staff

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).with_name("templates"))
AGENT_NAMES = {
    "qebul": "Qəbul", "tesnifat": "Təsnifat", "yoxlayici": "Yoxlayıcı",
    "analiz": "Analiz", "cavab": "Cavab", "teyinat": "Təyinat",
}


def display_date(value):
    return datetime.fromisoformat(value).strftime("%d.%m.%Y · %H:%M") if value else "—"


templates.env.filters["display_date"] = display_date


def render_form(request, categories, streets, values=None, errors=None, status_code=200):
    return templates.TemplateResponse(
        request=request,
        name="complaint.html",
        context={
            "page": "complaint",
            "categories": categories,
            "departments": {item["id"]: item["ad"] for item in sirket.departments()},
            "districts": {street["rayon_id"]: street["rayon"] for street in streets},
            "streets": streets,
            "values": values or {},
            "errors": errors or {},
        },
        status_code=status_code,
    )


@router.get("/muraciet", response_class=HTMLResponse)
def complaint_form(request: Request, receipt: str = ""):
    if receipt and (confirmed := repository.receipt(receipt)) and confirmed["reply"]:
        return RedirectResponse(request.url_for("track_complaint", tracking=receipt), status_code=303)
    return render_form(request, sirket.categories(), repository.addresses())


@router.post("/muraciet", response_class=HTMLResponse)
def submit_complaint(
    request: Request,
    category: Annotated[str, Form()] = "",
    district: Annotated[str, Form()] = "",
    street: Annotated[str, Form()] = "",
    description: Annotated[str, Form()] = "",
    phone: Annotated[str, Form()] = "",
):
    description = description.strip()
    phone = phone.strip()
    phone_digits = normalize_phone(phone)
    errors = {}
    if not 10 <= len(description) <= 1000:
        errors["description"] = "Təsvir 10–1000 simvol arasında olmalıdır."
    if phone and not phone_digits:
        errors["phone"] = "Telefon nömrəsini +994 XX XXX XX XX formatında yazın."
    if errors:
        values = dict(category=category, district=district, street=street, description=description, phone=phone[:30])
        return render_form(request, sirket.categories(), repository.addresses(), values, errors, status_code=422)

    tracking = jobs.enqueue(description, category, district, street, phone_digits)
    return RedirectResponse(request.url_for("track_complaint", tracking=tracking), status_code=303)


def tracking_page(request, tracking, fragment=False, error=None, status_code=200):
    job = jobs.get_job(tracking)
    receipt = repository.receipt(tracking) if not job or job["status"] == "complete" else None
    if not job and not (receipt and receipt["reply"]):
        raise HTTPException(status_code=404, detail="Müraciət tapılmadı.")
    state = job["status"] if job else "complete"
    logs = repository.agent_journal(tracking=tracking, after=job["log_after"]) if job else (
        repository.agent_journal(complaint_id=receipt["id"])
    )
    latest = {row["agent"]: row["decision"] for row in logs}
    steps = []
    for agent, name in AGENT_NAMES.items():
        if agent == "teyinat":
            break
        decision = latest.get(agent)
        outcome = "pending"
        if decision:
            if decision.get("error"):
                outcome = "failed"
            elif agent == "qebul" and decision.get("street_id") is None:
                outcome = "address"
            else:
                outcome = "done"
        if agent == "analiz" and state == "complete" and not decision:
            continue
        summary = None
        if decision:
            summary = "Analiz tamamlandı." if agent == "analiz" and outcome == "done" else (
                decision.get("summary") if agent != "analiz" else None
            )
        steps.append({"name": name, "outcome": outcome, "summary": summary})
    return templates.TemplateResponse(
        request=request,
        name="_tracking_progress.html" if fragment else "tracking.html",
        context={
            "page": "tracking", "tracking": tracking, "state": state,
            "running": state in {"queued", "processing"}, "steps": steps,
            "receipt": receipt, "address_error": error,
        },
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/izle/{tracking}", response_class=HTMLResponse)
def track_complaint(request: Request, tracking: str, fragment: bool = False):
    return tracking_page(request, tracking, fragment=fragment)


@router.post("/izle/{tracking}/unvan", response_class=HTMLResponse)
def clarify_address(request: Request, tracking: str, address: Annotated[str, Form()] = ""):
    job = jobs.get_job(tracking)
    if not job:
        raise HTTPException(status_code=404, detail="Müraciət tapılmadı.")
    if job["status"] == "address_required":
        address = address.strip()
        if not 2 <= len(address) <= 250:
            return tracking_page(request, tracking, error="Küçə adını yazın (2–250 simvol).", status_code=422)
        jobs.clarify(tracking, address)
    return RedirectResponse(request.url_for("track_complaint", tracking=tracking), status_code=303)


@router.get("/lovhe", response_class=HTMLResponse, dependencies=[Depends(require_staff)])
def board(request: Request, department: str = ""):
    departments = sirket.departments()
    selected = next((item["id"] for item in departments if str(item["id"]) == department), None)
    complaints = repository.open_complaints(selected)
    groups = {"Yeni": [], "Təyin edildi": [], "İcrada": [], "Gözləmədə": []}
    for item in complaints:
        groups.setdefault(item["status"], []).append(item)
    return templates.TemplateResponse(
        request=request,
        name="board.html",
        context={
            "page": "board",
            "departments": departments,
            "selected": selected,
            "groups": groups,
            "complaint_count": len(complaints),
            "merged": repository.merged_with_analysis(selected),
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get("/lovhe/{tracking}", response_class=HTMLResponse, dependencies=[Depends(require_staff)])
def board_complaint(request: Request, tracking: str, department: str = ""):
    complaint = repository.receipt(tracking)
    if not complaint:
        raise HTTPException(status_code=404, detail="Müraciət tapılmadı.")
    back_url = request.url_for("board")
    if department:
        back_url = back_url.include_query_params(department=department)
    logs = repository.agent_journal(complaint_id=complaint["id"])
    analysis = next((row for row in reversed(logs) if row["agent"] == "analiz"), None)
    return templates.TemplateResponse(
        request=request,
        name="journal.html",
        context={
            "page": "board", "complaint": complaint, "back_url": back_url,
            "logs": logs, "analysis": analysis, "agent_names": AGENT_NAMES,
        },
        headers={"Cache-Control": "no-store"},
    )
