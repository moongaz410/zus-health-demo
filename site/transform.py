#!/usr/bin/env python3
"""
transform.py

Parses synthetic HL7v2 ADT feeds (DG1 / AL1 segments) and maps them into
Zus Health's PUBLICLY PUBLISHED FHIR Relational Schema Data Dictionary:

    https://docs.zushealth.com/docs/data-dictionary

Only the `condition` and `allergy_intolerance` resource families are
implemented here (plus their `_code` / `_code_coding` support tables),
because those are the two table groups whose exact column definitions,
types, nullability, and enumerated values were verified directly against
the published dictionary. Nothing here calls a live Zus API or uses any
real patient data -- every message in data/ is synthetic.

After mapping, the script runs a small validation + duplicate-detection
pass (the same category of automated QA work described in the pipeline)
and writes three JSON artifacts consumed by the static site in site/data/:

    condition.json
    allergy_intolerance.json
    validation_report.json
    source_feeds.json          (raw ingested HL7, for the Source Data view)
"""

import json
import os
import re
import shutil
import uuid
from collections import defaultdict
from datetime import datetime, timezone

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
SITE_DIR = os.path.join(os.path.dirname(__file__), "..", "site")
OUT_DIR = os.path.join(SITE_DIR, "data")

# ---- Documented enumerations (copied verbatim from the data dictionary) ----
CONDITION_CLINICAL_STATUS = {"active", "inactive", "resolved"}
CONDITION_VERIFICATION_STATUS = {
    "unconfirmed", "provisional", "differential", "confirmed", "refuted", "entered-in-error"
}
ALLERGY_CLINICAL_STATUS = {"active", "inactive", "resolved"}
ALLERGY_VERIFICATION_STATUS = {"unconfirmed", "confirmed", "refuted", "entered-in-error"}
ALLERGY_TYPE = {"allergy", "intolerance"}
ALLERGY_CATEGORY = {"food", "medication", "environment", "biologic"}
ALLERGY_CRITICALITY = {"low", "high", "unable-to-assess"}

# ---- Coding-system URIs, keyed by the DG1-3.3 coding-method label ----
CONDITION_CODE_SYSTEMS = {
    "ICD10": "http://hl7.org/fhir/sid/icd-10-cm",
    "ICD10CM": "http://hl7.org/fhir/sid/icd-10-cm",
    "SNOMED": "http://snomed.info/sct",
    "SNOMEDCT": "http://snomed.info/sct",
    "SNM": "http://snomed.info/sct",
}
ICD10_LABELS = {"ICD10", "ICD10CM"}
SNOMED_LABELS = {"SNOMED", "SNOMEDCT", "SNM"}

# ---- AL1-2 Allergen Type Code -> documented allergy_intolerance.category ----
# AL1-2 is HL7's designated field for allergen category; prefer it over
# inferring category from the coding-system name.
ALLERGEN_TYPE_CATEGORY = {
    "DA": "medication",   # Drug allergy
    "FA": "food",         # Food allergy
    "EA": "environment",  # Environmental allergy
    "AA": "environment",  # Animal allergy
    "PA": "environment",  # Plant allergy
    "LA": "environment",  # Pollen allergy
    "MA": None,           # Miscellaneous -- no documented mapping
}

# AL1-4 Allergy Severity Code -> FHIR reaction.severity.
# NOTE: severity is a distinct axis from AllergyIntolerance.criticality (the
# potential for a *future* serious reaction). We surface severity on the
# reaction and separately derive a best-effort criticality heuristic
# (a severe observed reaction => high criticality).
SEVERITY_MAP = {"MI": "mild", "MO": "moderate", "SV": "severe"}
CRITICALITY_FROM_SEVERITY = {"SV": "high", "MO": "low", "MI": "low"}

# ---- Allergen coding-system URIs, keyed by the AL1-3.3 label ----
ALLERGY_CODE_SYSTEMS = {
    "RXNORM": "http://www.nlm.nih.gov/research/umls/rxnorm",
    "SNOMED": "http://snomed.info/sct",
    # DEMOALLERGENS has no real terminology -> a demo:// placeholder is emitted.
}

# ---- FHIR R4 terminology system URIs + code displays ----
# The generated resource_json is a conformant FHIR R4 resource -- the same shape
# Zus stores in the `resource_json` column of its relational tables.
FHIR_SYS = {
    "condition-clinical": "http://terminology.hl7.org/CodeSystem/condition-clinical",
    "condition-ver-status": "http://terminology.hl7.org/CodeSystem/condition-ver-status",
    "condition-category": "http://terminology.hl7.org/CodeSystem/condition-category",
    "allergy-clinical": "http://terminology.hl7.org/CodeSystem/allergyintolerance-clinical",
    "allergy-ver-status": "http://terminology.hl7.org/CodeSystem/allergyintolerance-verification",
}
CLINICAL_STATUS_DISPLAY = {"active": "Active", "inactive": "Inactive", "resolved": "Resolved"}
VERIFICATION_STATUS_DISPLAY = {
    "unconfirmed": "Unconfirmed", "provisional": "Provisional", "differential": "Differential",
    "confirmed": "Confirmed", "refuted": "Refuted", "entered-in-error": "Entered in Error",
}


def codeable_concept(system, code, display=None, text=None):
    """Build a FHIR CodeableConcept, omitting absent pieces."""
    cc = {}
    if code:
        coding = {"system": system, "code": code} if system else {"code": code}
        if display:
            coding["display"] = display
        cc["coding"] = [coding]
    if text:
        cc["text"] = text
    return cc


def prune(obj):
    """Drop keys whose value is None/{}/[] so the resource stays clean."""
    return {k: v for k, v in obj.items() if v not in (None, {}, [])}


def fhir_condition(cond_id, msg_ts, clinical, verification,
                   code_system, code, display, subject, onset, recorded):
    resource = {
        "resourceType": "Condition",
        "id": cond_id,
        "meta": prune({"versionId": "1", "lastUpdated": msg_ts}),
        "clinicalStatus": codeable_concept(
            FHIR_SYS["condition-clinical"], clinical, CLINICAL_STATUS_DISPLAY.get(clinical)),
        "verificationStatus": codeable_concept(
            FHIR_SYS["condition-ver-status"], verification, VERIFICATION_STATUS_DISPLAY.get(verification)),
        "category": [codeable_concept(
            FHIR_SYS["condition-category"], "encounter-diagnosis", "Encounter Diagnosis")],
        "code": codeable_concept(code_system, code, display, text=display),
        "subject": {"reference": f"Patient/{subject}"} if subject else None,
        "onsetDateTime": onset,
        "recordedDate": recorded,
    }
    return prune(resource)


def fhir_allergy(allergy_id, msg_ts, code_system, code, display, category,
                 criticality, subject, recorded, reaction_text, severity):
    reaction = prune({
        "manifestation": [codeable_concept(None, None, text=reaction_text)] if reaction_text else None,
        "severity": severity,
    })
    resource = {
        "resourceType": "AllergyIntolerance",
        "id": allergy_id,
        "meta": prune({"versionId": "1", "lastUpdated": msg_ts}),
        "clinicalStatus": codeable_concept(FHIR_SYS["allergy-clinical"], "active", "Active"),
        "verificationStatus": codeable_concept(FHIR_SYS["allergy-ver-status"], "confirmed", "Confirmed"),
        "type": "allergy",
        "category": [category] if category else None,  # FHIR category is a list of codes
        "criticality": criticality,
        "code": codeable_concept(code_system, code, display, text=display),
        "patient": {"reference": f"Patient/{subject}"} if subject else None,
        "recordedDate": recorded,
        "reaction": [reaction] if reaction.get("manifestation") else None,
    }
    return prune(resource)


# Stable namespace so re-running the pipeline yields identical ids/JSON
# (clean diffs, reproducible dedupe) instead of fresh uuid4()s each run.
DEMO_NS = uuid.uuid5(uuid.NAMESPACE_URL, "https://docs.zushealth.com/docs/data-dictionary#zus-demo")


def deterministic_id(*parts):
    return str(uuid.uuid5(DEMO_NS, "|".join(str(p) for p in parts)))


# Friendly labels for each source feed, shown in the Source Data view.
FEED_LABELS = {
    "athenahealth": "EHR-style API feed",
    "regional_hie": "Regional HIE feed",
}


# A feed whose newest message lags the newest feed by more than this is "stale".
FRESHNESS_THRESHOLD_HOURS = 24


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(ts):
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def parse_hl7_timestamp(ts):
    """Parse an HL7v2 TS, which is variable-precision (YYYY up to
    YYYYMMDDHHMMSS) and may carry a +/-ZZZZ timezone offset. Match the
    leading numeric run to the longest format that fits, padding missing
    lower-order components so date-only values aren't silently dropped."""
    if not ts:
        return None
    m = re.match(r"(\d{4,14})", ts.strip())
    if not m:
        return None
    digits = m.group(1)
    for length, fmt in ((14, "%Y%m%d%H%M%S"), (12, "%Y%m%d%H%M"),
                        (10, "%Y%m%d%H"), (8, "%Y%m%d"), (6, "%Y%m"), (4, "%Y")):
        if len(digits) >= length:
            try:
                return datetime.strptime(digits[:length], fmt).strftime("%Y-%m-%dT%H:%M:%SZ")
            except ValueError:
                return None
    return None


def read_messages_text(text):
    """Split raw HL7 text into individual MSH-delimited messages, each a list
    of segments. Kept text-based (no file I/O) so the same code runs at build
    time and live in the browser via Pyodide."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    messages, current = [], []
    for line in lines:
        if line.startswith("MSH") and current:
            messages.append(current)
            current = []
        current.append(line)
    if current:
        messages.append(current)
    return messages


def read_messages(path):
    """Split a .hl7 file into individual MSH-delimited messages."""
    with open(path, "r", encoding="utf-8") as f:
        return read_messages_text(f.read())


def field(segment, idx, default=""):
    parts = segment.split("|")
    return parts[idx] if idx < len(parts) else default


def component(value, idx, default=""):
    parts = value.split("^")
    return parts[idx] if idx < len(parts) and parts[idx] else default


def parse_message(segments, source_name):
    msh = next(s for s in segments if s.startswith("MSH"))
    pid = next((s for s in segments if s.startswith("PID")), None)
    dg1s = [s for s in segments if s.startswith("DG1")]
    al1s = [s for s in segments if s.startswith("AL1")]

    msg_ts = parse_hl7_timestamp(field(msh, 6))

    upid = None
    patient_name = None
    if pid:
        pid_id_field = field(pid, 3)
        upid = component(pid_id_field, 0) or None
        name_field = field(pid, 5)
        family = component(name_field, 0)
        given = component(name_field, 1)
        patient_name = f"{given} {family}".strip() or None

    conditions, allergies = [], []

    for dg1 in dg1s:
        set_id = field(dg1, 1)
        code_field = field(dg1, 3)
        code = component(code_field, 0)
        display = component(code_field, 1)
        system_name = component(code_field, 2)
        onset_hint = field(dg1, 5)

        system_label = system_name.upper()
        system_uri = CONDITION_CODE_SYSTEMS.get(system_label)

        cond_id = deterministic_id("condition", source_name, upid, set_id, code)
        code_group_id = deterministic_id("condition-code", source_name, upid, set_id, code)

        onset = parse_hl7_timestamp(onset_hint)
        fhir_resource = fhir_condition(
            cond_id, msg_ts, "active", "confirmed",
            system_uri, code, display or None, upid, onset, msg_ts)

        record = {
            "id": cond_id,
            "version": "1",
            "last_updated": msg_ts,
            "clinical_status": "active",
            "verification_status": "confirmed",
            "condition_category_id": None,
            "condition_code_id": code_group_id,
            "code_cci": None,
            "code_ccs": None,
            "code_hcc": None,
            "code_icd10cm": code if system_label in ICD10_LABELS else None,
            "code_snomed": code if system_label in SNOMED_LABELS else None,
            "code_display": display or None,
            "category_loinc": None,
            "subject_patient_id": upid,
            "encounter_id": None,
            "onset": onset,
            "abatement": None,
            "recorded_date": msg_ts,
            "recorder_practitioner_id": None,
            "asserter_practitioner_id": None,
            "builder_id": "demo-builder",
            "upid": upid,
            # Deterministic proxy for row-creation time so committed JSON is stable.
            "created_at": msg_ts,
            "resource_json": json.dumps(fhir_resource),
            "data_source": source_name,
            "_code_coding": {
                "condition_code_id": code_group_id,
                "system": system_uri if code else None,
                "code": code or None,
                "display": display or None,
            },
            "_patient_name": patient_name,
        }
        conditions.append(record)

    for al1 in al1s:
        set_id = field(al1, 1)
        allergen_type = field(al1, 2)          # AL1-2 Allergen Type Code
        code_field = field(al1, 3)
        code = component(code_field, 0)
        display = component(code_field, 1)
        system_name = component(code_field, 2)
        severity_raw = field(al1, 4)           # AL1-4 Allergy Severity Code
        reaction = field(al1, 5)

        category = ALLERGEN_TYPE_CATEGORY.get(allergen_type.upper())
        severity = SEVERITY_MAP.get(severity_raw.upper())
        criticality = CRITICALITY_FROM_SEVERITY.get(severity_raw.upper())

        system_uri = (ALLERGY_CODE_SYSTEMS.get(system_name.upper())
                      or (f"demo://{system_name}" if system_name else None))

        allergy_id = deterministic_id("allergy", source_name, upid, set_id, code)
        code_group_id = deterministic_id("allergy-code", source_name, upid, set_id, code)

        fhir_resource = fhir_allergy(
            allergy_id, msg_ts, system_uri, code, display or None, category,
            criticality, upid, msg_ts, reaction or None, severity)

        record = {
            "id": allergy_id,
            "version": "1",
            "last_updated": msg_ts,
            "clinical_status": "active",
            "verification_status": "confirmed",
            "type": "allergy",
            "category": category,
            "criticality": criticality,
            "allergy_intolerance_code_id": code_group_id,
            "patient_id": upid,
            "onset": None,
            "recorded_date": msg_ts,
            "last_occurrence": None,
            "builder_id": "demo-builder",
            "upid": upid,
            # Deterministic proxy for row-creation time so committed JSON is stable.
            "created_at": msg_ts,
            "resource_json": json.dumps(fhir_resource),
            "data_source": source_name,
            "_code_coding": {
                "allergy_intolerance_code_id": code_group_id,
                "system": system_uri,
                "code": code or None,
                "display": display or None,
            },
            "_reaction": reaction or None,
            "_reaction_severity": severity,
            "_patient_name": patient_name,
        }
        allergies.append(record)

    return conditions, allergies


def validate_and_dedupe(conditions, allergies):
    issues = []
    # id -> short reason for records rejected by a blocking error (blank code /
    # no patient). These are reported in QA and shown flagged, but not merged
    # into the accepted patient record.
    rejected = {}

    # --- Required-field + enum validation (rules taken directly from the dictionary) ---
    for c in conditions:
        label = f"condition {c['id'][:8]} ({c.get('_patient_name') or c['upid']})"
        if not c["_code_coding"]["code"]:
            issues.append({"severity": "error", "table": "condition", "record": label,
                            "message": "condition_code_coding.code is blank (DG1-3 had no code component)"})
            rejected[c["id"]] = "no code"
        if c["clinical_status"] not in CONDITION_CLINICAL_STATUS:
            issues.append({"severity": "error", "table": "condition", "record": label,
                            "message": f"clinical_status '{c['clinical_status']}' not in documented enum"})
        if c["verification_status"] not in CONDITION_VERIFICATION_STATUS:
            issues.append({"severity": "error", "table": "condition", "record": label,
                            "message": f"verification_status '{c['verification_status']}' not in documented enum"})
        if not c["upid"]:
            issues.append({"severity": "error", "table": "condition", "record": label,
                            "message": "missing upid -- cannot associate resource with a patient"})
            rejected.setdefault(c["id"], "no patient id")

    for a in allergies:
        label = f"allergy_intolerance {a['id'][:8]} ({a.get('_patient_name') or a['upid']})"
        if not a["_code_coding"]["code"]:
            issues.append({"severity": "error", "table": "allergy_intolerance", "record": label,
                            "message": "allergy_intolerance_code_coding.code is blank (AL1-3 had no code component)"})
            rejected[a["id"]] = "no code"
        if a["criticality"] and a["criticality"] not in ALLERGY_CRITICALITY:
            issues.append({"severity": "error", "table": "allergy_intolerance", "record": label,
                            "message": f"criticality '{a['criticality']}' not in documented enum"})
        if not a["criticality"]:
            issues.append({"severity": "warning", "table": "allergy_intolerance", "record": label,
                            "message": "AL1-4 severity code did not map to a documented criticality value"})
        if a["category"] is None:
            issues.append({"severity": "warning", "table": "allergy_intolerance", "record": label,
                            "message": "AL1-2 allergen type did not map to a documented category value"})
        if not a["upid"]:
            issues.append({"severity": "error", "table": "allergy_intolerance", "record": label,
                            "message": "missing upid -- cannot associate resource with a patient"})
            rejected.setdefault(a["id"], "no patient id")

    # --- Duplicate detection: same patient + same code, seen from more than one data_source ---
    # NOTE: the key is (upid, table, raw code) and deliberately excludes the
    # coding system, so the same raw code in two different systems would collide.
    # Adequate for this dataset; a production key would include the system URI.
    seen = defaultdict(list)
    for c in conditions:
        key = (c["upid"], "condition", c["_code_coding"]["code"])
        seen[key].append(c)
    for a in allergies:
        key = (a["upid"], "allergy_intolerance", a["_code_coding"]["code"])
        seen[key].append(a)

    duplicate_ids = set()
    for (upid, table, code), records in seen.items():
        if not upid or not code or len(records) < 2:
            continue
        sources = {r["data_source"] for r in records}
        if len(sources) > 1:
            ids = [r["id"] for r in records]
            duplicate_ids.update(ids)
            issues.append({
                "severity": "warning",
                "table": table,
                "record": f"{table} for {records[0].get('_patient_name') or upid}",
                "message": (
                    f"same {table} code '{code}' received from {len(sources)} different feeds "
                    f"({', '.join(sorted(sources))}) -- likely duplicate, candidate for reconciliation"
                ),
            })

    for r in conditions + allergies:
        r["_flags"] = {
            "duplicate": r["id"] in duplicate_ids,
            "rejected": r["id"] in rejected,
            "reject_reason": rejected.get(r["id"]),
        }

    return issues


def build_source_feed(filename, source_name, messages_raw):
    """Capture the raw ingested HL7 for the Source Data view: each message
    broken into its raw segments, plus a few extracted header highlights."""
    messages = []
    for segments in messages_raw:
        msh = next((s for s in segments if s.startswith("MSH")), "")
        pid = next((s for s in segments if s.startswith("PID")), "")
        name_field = field(pid, 5) if pid else ""
        patient_name = f"{component(name_field, 1)} {component(name_field, 0)}".strip()
        messages.append({
            "control_id": field(msh, 9) or None,
            "message_type": field(msh, 8) or None,
            "timestamp": parse_hl7_timestamp(field(msh, 6)),
            "patient_id": component(field(pid, 3), 0) if pid else None,
            "patient_name": patient_name or None,
            "segments": segments,
        })
    return {
        "filename": filename,
        "source_name": source_name,
        "label": FEED_LABELS.get(source_name, source_name),
        "message_count": len(messages),
        "messages": messages,
    }


def build_health(source_feeds, conditions, allergies, issues):
    """Per-feed volume + freshness metrics and derived alerts, for the
    integration-health dashboard. Freshness is measured against the newest
    message seen across all feeds (deterministic, unlike wall-clock time)."""
    all_ts = [m["timestamp"] for f in source_feeds for m in f["messages"] if m["timestamp"]]
    as_of = max(all_ts) if all_ts else None

    feeds = []
    for f in source_feeds:
        src = f["source_name"]
        ts_list = [m["timestamp"] for m in f["messages"] if m["timestamp"]]
        last_received = max(ts_list) if ts_list else None
        latency_hours, status = None, "unknown"
        if last_received and as_of:
            latency_hours = round((parse_iso(as_of) - parse_iso(last_received)).total_seconds() / 3600, 1)
            status = "stale" if latency_hours > FRESHNESS_THRESHOLD_HOURS else "ok"
        cond_n = sum(1 for c in conditions if c["data_source"] == src)
        allergy_n = sum(1 for a in allergies if a["data_source"] == src)
        feeds.append({
            "source_name": src,
            "label": f["label"],
            "messages": f["message_count"],
            "condition": cond_n,
            "allergy_intolerance": allergy_n,
            "total": cond_n + allergy_n,
            "last_received": last_received,
            "latency_hours": latency_hours,
            "status": status,
        })

    error_count = sum(1 for i in issues if i["severity"] == "error")
    warning_count = sum(1 for i in issues if i["severity"] == "warning")
    dup_groups = sum(1 for i in issues if "candidate for reconciliation" in i["message"])
    total = len(conditions) + len(allergies)
    error_rate = round(100 * error_count / total, 1) if total else 0.0

    alerts = []
    if error_count:
        alerts.append({"severity": "error",
                       "message": f"{error_count} record(s) failed validation and were not accepted "
                                  f"({error_rate}% of {total})"})
    for fh in feeds:
        if fh["status"] == "stale":
            alerts.append({"severity": "error",
                           "message": f"{fh['label']} is stale -- newest message lags the latest feed "
                                      f"by {fh['latency_hours']}h (last received {fh['last_received']})"})
    if dup_groups:
        alerts.append({"severity": "warning",
                       "message": f"{dup_groups} cross-feed duplicate group(s) awaiting reconciliation"})
    if not alerts:
        alerts.append({"severity": "ok", "message": "All integration-health checks passing"})

    return {
        "as_of": as_of,
        "freshness_threshold_hours": FRESHNESS_THRESHOLD_HOURS,
        "error_rate_pct": error_rate,
        "duplicate_groups": dup_groups,
        "feeds": feeds,
        "alerts": alerts,
        "issue_count": {"error": error_count, "warning": warning_count},
    }


def run_pipeline(feeds):
    """Pure, file-I/O-free transform. `feeds` is {filename: raw_hl7_text}.
    Returns the four artifacts as in-memory objects. This is the single source
    of truth for the transform: main() calls it at build time, and the static
    site calls this exact function live in the browser via Pyodide -- so the
    output on the page is provably produced by this code, not hand-authored."""
    all_conditions, all_allergies, source_feeds = [], [], []

    for filename in sorted(feeds):
        if not filename.endswith(".hl7"):
            continue
        source_name = filename.replace("feed_", "").replace(".hl7", "")
        messages_raw = read_messages_text(feeds[filename])
        for segments in messages_raw:
            conditions, allergies = parse_message(segments, source_name)
            all_conditions.extend(conditions)
            all_allergies.extend(allergies)
        source_feeds.append(build_source_feed(filename, source_name, messages_raw))

    issues = validate_and_dedupe(all_conditions, all_allergies)
    health = build_health(source_feeds, all_conditions, all_allergies, issues)

    report = {
        "generated_at": now_iso(),
        "as_of": health["as_of"],
        "freshness_threshold_hours": health["freshness_threshold_hours"],
        "records_processed": {
            "condition": len(all_conditions),
            "allergy_intolerance": len(all_allergies),
        },
        "issue_count": health["issue_count"],
        "error_rate_pct": health["error_rate_pct"],
        "duplicate_groups": health["duplicate_groups"],
        "feeds": health["feeds"],
        "alerts": health["alerts"],
        "issues": issues,
    }

    return {
        "condition": all_conditions,
        "allergy_intolerance": all_allergies,
        "validation_report": report,
        "source_feeds": source_feeds,
    }


def main():
    # Read raw feeds from disk, run the pure pipeline, write artifacts.
    feeds = {}
    for filename in sorted(os.listdir(DATA_DIR)):
        if filename.endswith(".hl7"):
            with open(os.path.join(DATA_DIR, filename), "r", encoding="utf-8") as f:
                feeds[filename] = f.read()

    artifacts = run_pipeline(feeds)

    os.makedirs(OUT_DIR, exist_ok=True)
    for name in ("condition", "allergy_intolerance", "source_feeds", "validation_report"):
        with open(os.path.join(OUT_DIR, f"{name}.json"), "w", encoding="utf-8") as f:
            json.dump(artifacts[name], f, indent=2)

    # Publish the raw feeds + this transform's source into the static site so a
    # reviewer can re-run the exact pipeline in-browser (see site/app.js).
    for filename, text in feeds.items():
        with open(os.path.join(OUT_DIR, filename), "w", encoding="utf-8") as f:
            f.write(text)
    shutil.copy(os.path.abspath(__file__), os.path.join(SITE_DIR, "transform.py"))

    report = artifacts["validation_report"]
    print(f"Processed {len(artifacts['condition'])} condition record(s), "
          f"{len(artifacts['allergy_intolerance'])} allergy_intolerance record(s).")
    print(f"Validation: {report['issue_count']['error']} error(s), "
          f"{report['issue_count']['warning']} warning(s).")


if __name__ == "__main__":
    main()
