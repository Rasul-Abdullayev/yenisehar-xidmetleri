from datetime import timedelta
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .agent_client import AgentError, decide
from .repository import sirket

ASSET_TYPES = {
    "su_kesintisi": "Su xətti seqmenti", "su_tezyiqi": "Su xətti seqmenti",
    "su_sizmasi": "Su xətti seqmenti", "kanalizasiya": "Kanalizasiya quyusu",
    "quyu_qapagi": "Kanalizasiya quyusu", "istilik_yoxdur": "İstilik xətti seqmenti",
    "istilik_zeif": "İstilik xətti seqmenti", "qaz_iyi": "Qaz paylayıcı",
    "qaz_kesintisi": "Qaz paylayıcı", "svetofor": "Svetofor",
    "zibil_dasinmir": "Zibil konteyneri", "konteyner_zedeli": "Zibil konteyneri",
    "kuce_isigi": "Küçə işığı", "agac_yixilib": "Ağac",
    "agac_kesimi": "Ağac", "park_avadanliq": "Oyun meydançası",
}
URGENCY_ORDER = {"aşağı": 0, "orta": 1, "yüksək": 2}
ETHICS_WORDING = re.compile(
    r"\brüşvət\w*\b|\b(?:pul\w*|ödəniş\w*|haqq)\s+(?:tələb\s+et\w*|istə\w*)\b|"
    r"\b(?:pul|ödəniş)\s+(?:verməyimi|ödəməyimi)\s+istə\w*\b"
)


class Discrepancy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["kateqoriya", "təcililik", "hava"]
    quote: str
    rule_id: int | None


class AnalysisDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    discrepancies: list[Discrepancy]


def fold(text):
    return text.replace("İ", "i").replace("I", "ı").casefold()


def normalize_phone(value):
    if not re.fullmatch(r"[+0-9() .-]{1,30}", value):
        return ""
    digits = re.sub(r"[^0-9]", "", value)
    if len(digits) == 12 and digits.startswith("994"):
        digits = digits[3:]
    elif len(digits) == 10 and digits.startswith("0"):
        digits = digits[1:]
    return digits if len(digits) == 9 else ""


def evidence(table, number, detail):
    return {"table": table, "number": number, "detail": detail}


def finding(kind, risk, recommendation, proof):
    return {"kind": kind, "risk": risk, "recommendation": recommendation, "evidence": proof}


def repeat_findings(phone, street_id, category):
    matches = sirket.find_citizen(phone=phone) if phone else []
    if len(matches) != 1:
        return None, [], "Təkrar narazılıq: qeydiyyatlı vətəndaş birmənalı müəyyən edilmədi."
    citizen_id = matches[0]["id"]
    history = sirket.citizen_history(citizen_id, limit=10, category=category, street_id=street_id)
    if not history:
        return citizen_id, [], ""
    return citizen_id, [finding(
        "Təkrar narazılıq", "orta" if len(history) >= 2 else "aşağı",
        "Əvvəlki müraciətlərin nəticəsini yoxlayın." if len(history) == 1 else
        "Təkrar müraciətləri birlikdə nəzərdən keçirmək üçün şöbə müdirinə yönləndirin.",
        [evidence("complaints", row["id"], f'{row["tracking_no"]} · {row["status"]} · {row["created_at"]}')
         for row in history],
    )], ""


def overdue_finding(street_id, now):
    rows = [row for row in sirket.overdue_complaints(now=now)
            if row["street_id"] == street_id and row["status"] != "Birləşdirildi"]
    if rows:
        return finding(
            "Gecikmə", "yüksək" if any(row["urgency"] == "yüksək" for row in rows) else "orta",
            "Gecikmiş müraciətlərin vəziyyətini yoxlayın və məsul şöbədən yeni icra vaxtı alın.",
            [evidence("complaints", len(rows), "Bu küçədə son tarixi keçmiş açıq müraciət sayı")] +
            [evidence("complaints", row["id"], f'{row["tracking_no"]} · son tarix {row["deadline"]}')
             for row in rows[:5]],
        )
    return None


def asset_finding(street_id, category):
    asset_type = ASSET_TYPES.get(category)
    if not asset_type:
        return None
    assets = [row for row in sirket.assets_on_street(street_id, category)
              if row["nov"] == asset_type and row["qeza_temiri_sayi"] >= 5]
    if assets:
        return finding(
            "Təkrar qəza təmiri", "yüksək" if assets[0]["qeza_temiri_sayi"] >= 10 else "orta",
            "Obyektə baxış keçirin və təkrar təmirin səbəbini araşdırın.",
            [item for asset in assets[:5] for item in (
                evidence("assets", asset["id"], f'{asset["nov"]} · quraşdırılıb {asset["qurasdirma_ili"]} · {asset["veziyyet"]}'),
                evidence("asset_maintenance", asset["qeza_temiri_sayi"], f'{asset["kod"]} obyekti üzrə qəza təmiri sayı'),
            )],
        )
    return None


def repair_invoices(street, category, department_id, now):
    paid_invoices = sirket.query("""
        SELECT i.id, i.tesvir, i.mebleg_azn, i.work_order_id, w.id AS linked_order,
               w.bitme, c.street_id AS order_street, c.category AS order_category,
               MAX(p.tarix) AS paid_at, GROUP_CONCAT(p.id) AS payment_ids,
               ROUND(SUM(p.mebleg_azn), 2) AS paid_amount
        FROM invoices i
        JOIN payments p ON p.invoice_id = i.id AND p.tarix <= ?
        LEFT JOIN work_orders w ON w.id = i.work_order_id
        LEFT JOIN complaints c ON c.id = w.complaint_id
        WHERE i.sobe_id = ? AND i.status = 'ödənilib'
        GROUP BY i.id
        HAVING ROUND(SUM(p.mebleg_azn), 2) >= ROUND(i.mebleg_azn, 2)
        ORDER BY paid_at DESC, i.id DESC
    """, (now.isoformat(timespec="minutes"), department_id))
    canonical = r"(?<!\w)" + re.escape(fold(street["ad"])) + r"(?!\w)"
    for invoice in paid_invoices:
        description = fold(invoice["tesvir"] or "")
        if not re.search(canonical, description) or not re.search(r"təmir|bərpa|dəyişdirilm|yenilənm|asfalt", description):
            continue
        if invoice["order_street"] not in (None, street["id"]) or invoice["order_category"] not in (None, category):
            continue
        yield invoice


def finance_findings(street, category, department_id, now):
    results = []
    for invoice in repair_invoices(street, category, department_id, now):
        cutoff = max(invoice["paid_at"], invoice["bitme"] or "")
        followups = sirket.query("""
            SELECT id, tracking_no, created_at, COUNT(*) OVER () AS matching_count
            FROM complaints WHERE street_id = ? AND category = ?
                AND julianday(created_at) > julianday(?)
                AND (length(?) > 10 OR date(created_at) > date(?))
                AND created_at <= ?
            ORDER BY created_at DESC, id DESC LIMIT 3
        """, (street["id"], category, cutoff, cutoff, cutoff, now.isoformat(timespec="minutes")))
        if not followups:
            continue
        no_order = not invoice["linked_order"]
        invoice_fact = f'{invoice["tesvir"]} · ödənilib {invoice["paid_amount"]:.2f} AZN'
        if no_order:
            invoice_fact += " · iş sifarişi tapılmadı"
        proof = [evidence("invoices", invoice["id"], invoice_fact)]
        proof += [evidence("payments", int(number), f'Ödəniş qeydi · son ödəniş {invoice["paid_at"]}')
                  for number in invoice["payment_ids"].split(",")]
        if not no_order:
            proof.append(evidence("work_orders", invoice["linked_order"], "Faktura ilə əlaqəli iş sifarişi"))
        proof.append(evidence("complaints", followups[0]["matching_count"], "Sonrakı eyni kateqoriyalı müraciət sayı"))
        proof.extend(evidence("complaints", row["id"], f'{row["tracking_no"]} · {row["created_at"]}') for row in followups)
        results.append(finding(
            "Ödənişdən sonra təkrar şikayət", "yüksək" if no_order else "orta",
            "Ödənişi və faktiki görülən işi yerində yoxlayın." if no_order else
            "İşin qəbul aktını və sonrakı şikayətlərin səbəbini tutuşdurun.",
            proof,
        ))
        if len(results) >= 3:
            break
    return results


def ethics_findings(description, now):
    text = fold(description)
    if not ETHICS_WORDING.search(text):
        return [], ""
    employees = [
        row for row in sirket.query("SELECT id, ad_soyad FROM employees")
        if re.search(r"(?<!\w)" + re.escape(fold(row["ad_soyad"])) + r"(?!\w)", text)
    ]
    if len(employees) != 1:
        return [], "Etik yoxlama: mətndə işçi birmənalı müəyyən edilmədi."
    employee = employees[0]
    reports = sirket.query("""
        SELECT id, status, COUNT(*) OVER () AS report_count FROM ethics_reports
        WHERE haqqinda_employee_id = ? AND vaxt <= ? ORDER BY vaxt DESC, id DESC LIMIT 5
    """, (employee["id"], now.isoformat(timespec="minutes")))
    count = reports[0]["report_count"] if reports else 0
    return [finding(
        "Etik şikayət əlaməti", "yüksək" if count >= 2 else "orta",
        "Yeni iddianı etik araşdırmaya yönləndirin və varsa, əvvəlki qeydlərlə tutuşdurun.",
        [evidence("employees", employee["id"], employee["ad_soyad"]),
         evidence("ethics_reports", count, "Həmin işçi haqqında əvvəlki şikayət sayı")] +
        [evidence("ethics_reports", row["id"], row["status"]) for row in reports],
    )], ""


def weather_conflict(quote, weather):
    text = fold(quote)
    temperature = re.search(r"(?<!\d)(-?\d+(?:[.,]\d+)?)\s*(?:°\s*c|dərəcə)", text)
    if temperature and weather["temp_min"] is not None and weather["temp_max"] is not None:
        reading = float(temperature.group(1).replace(",", "."))
        return not weather["temp_min"] - 1 <= reading <= weather["temp_max"] + 1
    if weather["yagis_mm"] == 0 and not re.search(r"yağmay\w*|yağmad\w*|yağışsız", text):
        return bool(re.search(r"leysan|yağış\w*\s+yağ\w*", text))
    return False


def semantic_findings(client, model, tracking, description, street, category, urgency, rules, now):
    findings = []
    skipped = []
    mentioned = sirket.find_street(description)
    if mentioned and mentioned["id"] != street["id"]:
        findings.append(finding(
            "Ünvan uyğunsuzluğu", "orta", "İcraçını göndərməzdən əvvəl dəqiqləşdirilmiş ünvanı yoxlayın.",
            [evidence("streets", mentioned["id"], f'Mətndə göstərilib: {mentioned["ad"]}'),
             evidence("streets", street["id"], f'Təsdiqlənmiş küçə: {street["ad"]}')],
        ))

    weather_day = now.date() - timedelta(days=1) if re.search(r"\bdünən\b", fold(description)) else now.date()
    weather = sirket.weather_on(weather_day)
    if not weather:
        skipped.append("Hava yoxlaması: həmin gün üçün baza qeydi yoxdur.")

    sentences = re.split(r"(?<=[.!?;])\s+|\n+", description)
    public_text = " ".join(
        sentence for sentence in sentences
        if not ETHICS_WORDING.search(fold(sentence)) and
        not re.search(r"\b(?:faktura|hesab-faktura|iban|ödəniş|manat|azn)\b", fold(sentence))
    )
    public_text = re.sub(r"\+?\d(?:[ ()-]*\d){8,11}(?!\d)", "[nömrə]", public_text).strip()
    if not public_text:
        return findings, skipped + ["Mətnlə təsnifatın tutuşdurulması üçün uyğun mətn hissəsi yoxdur."]
    try:
        decision = decide(client, model, "analiz", AnalysisDecision, {
            "description": public_text, "category": category, "urgency": urgency,
            "weather": weather, "weather_day": str(weather_day), "urgency_rules": list(rules.values()),
        })
    except AgentError:
        return findings, skipped + ["Mətnlə təsnifatın avtomatik tutuşdurulması tamamlanmadı."]

    seen = set()
    for item in decision.discrepancies:
        quote = item.quote.strip()
        if len(quote) < 6 or len(quote) > 240 or quote not in public_text or item.kind in seen:
            continue
        supporting_quote = evidence("complaints", tracking, quote)
        if item.kind == "kateqoriya":
            kind, risk = "Kateqoriya uyğunsuzluğu", "orta"
            recommendation = "Mətndəki problemi və seçilmiş kateqoriyanı yenidən tutuşdurun."
            base = evidence("categories", category["kod"], category["ad"])
        elif item.kind == "təcililik":
            rule = rules.get(item.rule_id)
            if not rule or item.rule_id not in range(1, 9) or URGENCY_ORDER[rule["tecililik"]] <= URGENCY_ORDER[urgency]:
                continue
            kind, risk = "Təcililik uyğunsuzluğu", rule["tecililik"]
            recommendation = "Qeyd edilmiş qaydanın bu müraciətə tətbiqini yoxlayın."
            base = evidence("urgency_rules", item.rule_id, rule["veziyyet"])
        else:
            if not weather or not weather_conflict(quote, weather):
                continue
            kind, risk = "Hava məlumatı ilə uyğunsuzluq", "aşağı"
            recommendation = "Hadisənin tarixini və yerindəki şəraiti dəqiqləşdirin."
            base = evidence("weather_daily", weather["tarix"],
                            f'{weather["temp_min"]}–{weather["temp_max"]} °C · {weather["yagis_mm"]} mm yağıntı')
        seen.add(item.kind)
        findings.append(finding(kind, risk, recommendation, [base, supporting_quote]))
    return findings, skipped


def analyze(client, model, job, street, category, urgency, rules, now):
    citizen_id, findings, skipped_identity = repeat_findings(job.get("phone", ""), street["id"], category["kod"])
    skipped = [skipped_identity] if skipped_identity else []
    for item in (overdue_finding(street["id"], now), asset_finding(street["id"], category["kod"])):
        if item:
            findings.append(item)
    findings.extend(finance_findings(street, category["kod"], category["sobe_id"], now))
    ethics, skipped_ethics = ethics_findings(job["description"], now)
    findings.extend(ethics)
    if skipped_ethics:
        skipped.append(skipped_ethics)
    discrepancies, skipped_semantic = semantic_findings(
        client, model, job["tracking_no"], job["description"], street, category, urgency, rules, now,
    )
    findings.extend(discrepancies)
    return citizen_id, {
        "summary": "Analiz tamamlandı.",
        "analysis_result": f"{len(findings)} tapıntı" if findings else "Problem aşkar edilmədi.",
        "findings": findings,
        "skipped_checks": skipped + skipped_semantic,
    }
