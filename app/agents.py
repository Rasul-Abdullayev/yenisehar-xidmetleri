import re
from time import perf_counter
from typing import Literal

from openai import OpenAI
from pydantic import BaseModel, ConfigDict

from . import repository
from .agent_client import AgentError, decide, openai_settings
from .analysis import analyze
from .repository import sirket

URGENCIES = ("aşağı", "orta", "yüksək")


class Intake(BaseModel):
    model_config = ConfigDict(extra="forbid")
    street_id: int | None
    reason: str


class Classification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: str
    department_id: int
    urgency: Literal["aşağı", "orta", "yüksək"]
    reason: str


class Verification(Classification):
    rule_ids: list[int]
    planned_work_id: int | None
    duplicate_id: int | None


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    reason: str


class AddressRequired(Exception):
    pass


def resolve_address(description, selected_street, district):
    mentioned = sirket.find_street(description)
    if selected_street:
        canonical = sirket.find_street(selected_street["ad"])
        if canonical and canonical["ad"] != selected_street["ad"]:
            return None
        if mentioned and mentioned["ad"] != selected_street["ad"]:
            return None
    candidate = selected_street or mentioned
    if candidate and district and str(candidate["rayon_id"]) != district:
        return None
    return candidate


def validate_classification(decision, categories, departments):
    category = categories.get(decision.category)
    if not category or category["sobe_id"] != decision.department_id or decision.department_id not in departments:
        raise AgentError("Agent bazaya uyğun kateqoriya və şöbə qaytarmadı.")


def verification_result(decision, plans, candidates, rules, original):
    plan = plans.get(decision.planned_work_id)
    if plan and plan["sobe_id"] != decision.department_id:
        plan = None
    matching = [row for row in candidates if row["category"] == decision.category]
    duplicate = next((row for row in matching if row["id"] == decision.duplicate_id), None)

    rule_ids = set(decision.rule_ids).intersection(rules) - {9, 10}
    urgency = decision.urgency
    for number in rule_ids:
        if number in range(1, 9):
            urgency = max(urgency, rules[number]["tecililik"], key=URGENCIES.index)
    if plan:
        rule_ids.add(10)
    if len(matching) >= 2 and 9 in rules:
        rule_ids.add(9)
        duplicate = duplicate or matching[0]
        base_urgency = original.urgency if original.category == decision.category else urgency
        raised = URGENCIES[min(URGENCIES.index(base_urgency) + 1, len(URGENCIES) - 1)]
        urgency = max(urgency, raised, key=URGENCIES.index)
    return plan, duplicate, sorted(rule_ids), urgency


def reply_templates(plan, duplicate, rule_ids):
    kinds = []
    if set(rule_ids).intersection({1, 2, 3, 4, 5, 6}):
        kinds.append("qəza")
    if plan:
        kinds.append("planlı_iş")
    if duplicate:
        kinds.append("təkrar")
    if not kinds or kinds == ["qəza"]:
        kinds.append("qəbul")

    approved = {}
    for kind in kinds:
        text = sirket.response_template(kind)
        if not text:
            raise AgentError("Cavab şablonu bazada yoxdur.")
        if kind == "qəza":
            text = text.replace(", qəza briqadası məlumatlandırılıb", "")
            text = text.replace(" Təhlükəsizliyiniz üçün: {tovsiye}.", "")
        if kind == "planlı_iş":
            text = text.replace("İşlər {bitme} tarixində başa çatacaq.", "İşlərin {bitme} tarixində başa çatması planlaşdırılır.")
        if kind == "təkrar":
            text = text.replace(" daxil olub və üzərində iş gedir", " daxil olub")
        approved[kind] = text
    return approved


def split_sentences(text):
    return re.split(r"(?<=[.!?])\s+", " ".join(text.split()))


def approve_reply(draft, approved):
    sentences = list(dict.fromkeys(
        sentence for template in approved.values() for sentence in split_sentences(template)
    ))
    proposed = split_sentences(draft)
    if len(proposed) == len(sentences) and set(proposed) == set(sentences):
        return " ".join(proposed), True
    return " ".join(sentences), False


def process_complaint(job):
    tracking = job["tracking_no"]
    description = job["description"]
    stage = "qebul"
    started = perf_counter()

    def record(decision):
        repository.write_agent_log(tracking, stage, decision, perf_counter() - started)

    clarification = job["clarification"]
    if clarification:
        local_street = sirket.find_street(clarification) or sirket.find_street(f"{clarification} küçəsi")
    else:
        selected = None
        if job["street"]:
            selected = next((row for row in repository.addresses() if str(row["id"]) == job["street"]), None)
        local_street = resolve_address(description, selected, job["district"])
    if not local_street:
        record({
            "street_id": None, "reason": "Küçə tapılmadı və ya ünvan məlumatları ziddiyyətlidir.",
        })
        raise AddressRequired

    try:
        key, model = openai_settings()
        with OpenAI(api_key=key, timeout=20, max_retries=1) as client:
            intake = decide(client, model, stage, Intake, {
                "description": description, "street": local_street,
                "address_correction": clarification or None,
            })
            if intake.street_id != local_street["id"]:
                record({**intake.model_dump(), "street_id": None})
                raise AddressRequired
            street_name = f'{local_street["ad"]} · {local_street["rayon"]}'
            record({**intake.model_dump(), "summary": street_name, "facts": [street_name]})

            stage, started = "tesnifat", perf_counter()
            categories = {row["kod"]: {
                key: row[key] for key in ("kod", "ad", "sobe_id", "default_tecililik", "acar_sozler")
            } for row in sirket.categories()}
            departments = {row["id"]: row["ad"] for row in sirket.departments()}
            context = {
                "description": description, "category_hint": job["category"] or None,
                "categories": list(categories.values()), "departments": departments,
            }
            original = decide(client, model, stage, Classification, context)
            validate_classification(original, categories, departments)
            record({
                **original.model_dump(),
                "summary": f"{departments[original.department_id]} · {original.urgency} təcililik",
                "facts": [categories[original.category]["ad"], departments[original.department_id]],
            })

            stage, started = "yoxlayici", perf_counter()
            now = repository.local_now()
            plans = {row["id"]: row for row in sirket.planned_works_at(local_street["id"], at=now)
                     if row["status"] != "ləğv edilib"}
            candidates = [
                {**{key: row[key] for key in ("id", "category", "tracking_no", "status")},
                 "description": row["text"][:300] if row["text"] else ""}
                for row in sirket.similar_open_complaints(local_street["id"], None, now=now)
                if row["status"] != "Birləşdirildi" and row["tracking_no"]
                and row["created_at"] <= now.isoformat(timespec="minutes")
            ]
            rules = {row["id"]: row for row in sirket.urgency_rules()}
            verified = decide(client, model, stage, Verification, {
                **context, "original": original.model_dump(), "street": local_street,
                "planned_works": list(plans.values()), "open_complaints": candidates,
                "urgency_rules": list(rules.values()),
            })
            validate_classification(verified, categories, departments)
            plan, duplicate, rule_ids, urgency = verification_result(verified, plans, candidates, rules, original)
            duplicate_id = duplicate["id"] if duplicate else None
            facts = []
            if plan:
                facts.append(f'{plan["nov"]} · bitmə vaxtı {plan["bitme"].replace("T", " ")}')
            if duplicate:
                facts.append(f'Oxşar açıq müraciət: {duplicate["tracking_no"]}')
            facts.extend(f'{number}-cu qayda: {rules[number]["veziyyet"]}' for number in rule_ids)
            no_matches = "Müraciətlə əlaqəli planlı iş və oxşar açıq müraciət tapılmadı."
            result_summary = facts[0] if facts else no_matches
            if (original.category, original.department_id, original.urgency) != (verified.category, verified.department_id, urgency):
                result_summary += (
                    f' Yekun qərar: {categories[verified.category]["ad"]} · '
                    f"{departments[verified.department_id]} · {urgency} təcililik."
                )
            record({
                "original": original.model_dump(), "proposal": verified.model_dump(),
                "final": {
                    "category": verified.category, "department_id": verified.department_id,
                    "urgency": urgency, "planned_work_id": plan["id"] if plan else None,
                    "duplicate_id": duplicate_id, "rule_ids": rule_ids,
                },
                "reason": verified.reason,
                "rule_details": [rules[number]["izah"] for number in rule_ids],
                "summary": result_summary,
                "facts": facts or [no_matches],
            })

            stage, started = "analiz", perf_counter()
            citizen_id, analysis = analyze(
                client, model, job, local_street, categories[verified.category], urgency, rules, now,
            )
            record(analysis)

            stage, started = "cavab", perf_counter()
            approved = reply_templates(plan, duplicate, rule_ids)
            draft = decide(client, model, stage, Reply, {"templates": approved})
            reply, used_draft = approve_reply(draft.text, approved)
            record({
                "templates": list(approved), "reason": draft.reason,
                "used_agent_draft": used_draft, "draft": reply,
                "summary": "Rəsmi cavab hazırlandı.", "facts": list(approved),
            })

        stage, started = "teyinat", perf_counter()
        return repository.create_complaint(
            tracking, verified.category, verified.department_id, departments[verified.department_id],
            urgency, local_street, description, plan, duplicate_id, reply, started, citizen_id=citizen_id,
        )
    except repository.StaleComplaint as error:
        record({"error": str(error)})
        raise AgentError(str(error)) from error
    except AgentError as error:
        record({"error": str(error)})
        raise
