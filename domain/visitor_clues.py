"""Clue sessions on top of a recorded desk lookup.

A folk name (俗名) can be owned by several minerals depending on region and hall.
The original ``search`` receipt freezes the candidate minerals and the lexical
evidence (name claims) that produced them.  A front desk then records visitor
clues against that same request:

* every clue is grounded in one of the receipt's own word-meaning evidence rows;
  when a clue states both region and hall they must be supported by that one row;
* clues narrow the candidate set by intersecting the evidence rows they admit;
* a clue can be withdrawn by its stable id, which widens the judgment again and
  restores the candidates it had excluded;
* compatible submissions from two workstations all persist; incompatible ones are
  rejected with a machine code and a human-readable reason (concurrent calls are
  serialized by the SQLite write lock and re-check the latest committed clues);
* a withdrawn clue is kept as a tombstone: retrying its original entry neither
  restores it nor inserts a second record;
* the current cabinet is projected only when exactly one mineral remains;
* the clarification view always exposes the original candidates and the current
  judgment together with the clue ledger.
"""
from hashlib import sha256
import json
import os
import re
import time

from runtime.dispatch import canonical
from runtime.errors import BusinessError

from domain import cabinet_catalog as catalog, glossary, museum_types as types, visitor_search
from domain.visitor_ledger import read_log

CLUE_LIMIT = 30

# Deterministic phrase-to-scope hints for free Chinese clue sentences.  Structured
# region/hall fields always take precedence; extraction never guesses when a
# dimension mentions more than one registered value.
REGION_KEYWORDS = {
    "RIDGE": ("山脊", "山岭", "山坳", "岭脉", "山脊线", "岭上"),
    "NORTH": ("北区", "北方", "北部", "北地"),
    "SOUTH": ("南区", "南方", "南部", "南地"),
    "COAST": ("海岸", "海边", "沿海", "海滨", "岸畔"),
    "RIVER": ("河边", "江畔", "河岸", "江边", "河旁"),
    "OVERSEAS": ("海外", "舶来", "国外", "远洋"),
}
HALL_KEYWORDS = {
    "NORTH-HALL": ("北厅", "北馆", "北展厅", "北面展厅"),
    "EAST-HALL": ("东厅", "东馆", "东展厅", "东面展厅"),
    "STUDY": ("研学室", "研究室", "自习室", "研学间"),
}
CODE_TOKEN = re.compile(r"(?<![A-Z0-9-])[A-Z][A-Z0-9-]{1,39}(?![A-Z0-9-])")


def pick(body, *names):
    """First supplied, non-null field among the accepted transport spellings."""
    for name in names:
        if name in body and body[name] is not None:
            return body[name]
    return None


def _identifier(value, field):
    if value is None:
        return None
    return types.identifier(value, field)


def extract_scope(text, conn):
    """Recover structured scope hints from a visitor sentence without NLP guesses."""
    region = "GLOBAL"
    hall = "ALL"
    if not text:
        return region, hall
    upper = text.upper()
    # Hall codes such as NORTH-HALL contain the region-looking token NORTH; mask
    # registered hall codes first so a hall mention is not also read as a region.
    hall_codes = [row["code"] for row in conn.execute("SELECT code FROM gallery_halls")]
    masked = upper
    for code in sorted(hall_codes, key=len, reverse=True):
        masked = masked.replace(code.upper(), " " * len(code))
    region_hits = {
        code for code in types.ALLOWED_REGION
        if code != "GLOBAL" and re.search(r"(?<![A-Z0-9-])" + re.escape(code) + r"(?![A-Z0-9-])", masked)
    }
    for code, words in REGION_KEYWORDS.items():
        if any(word in text for word in words):
            region_hits.add(code)
    if len(region_hits) == 1:
        region = next(iter(region_hits))
    hall_hits = set()
    for code in hall_codes:
        if code.upper() in upper:
            hall_hits.add(code)
    for code, words in HALL_KEYWORDS.items():
        if any(word in text for word in words):
            hall_hits.add(code)
    titles = conn.execute("SELECT code,title FROM gallery_halls").fetchall()
    folded = types.normalized(text)
    for row in titles:
        if types.normalized(row["title"]) and types.normalized(row["title"]) in folded:
            hall_hits.add(row["code"])
    if len(hall_hits) == 1:
        hall = next(iter(hall_hits))
    return region, hall


def parse_clue_body(conn, body, role, *, require_clue_id=False):
    if not isinstance(body, dict):
        raise BusinessError("Command body must be an object", 400)
    ref = _identifier(pick(body, "request_id", "request", "lookup", "lookup_ref", "request_ref"), "request_id")
    if ref is None:
        raise BusinessError("request_id is required for a clue session", 422, code="fields")
    clue_id = _identifier(pick(body, "clue_id", "clue", "clue_ref", "id"), "clue_id")
    if require_clue_id and clue_id is None:
        raise BusinessError("clue_id is required to withdraw a specific clue", 422, code="fields")
    station = pick(body, "station", "station_id", "workstation", "desk", "terminal")
    station = types.name(station, "station", lo=1, hi=64) if station is not None else f"DESK-{role.upper()}"
    raw_text = pick(body, "text", "clue_text", "sentence", "statement", "content")
    clue_text = types.name(raw_text, "clue text", lo=1, hi=400) if raw_text is not None else ""
    region_supplied = body.get("region") is not None
    hall_supplied = body.get("hall") is not None
    region = types.enum_value(body.get("region", "GLOBAL"), "region", types.ALLOWED_REGION)
    hall = types.identifier(body.get("hall", "ALL"), "hall")
    if hall != "ALL" and not conn.execute("SELECT 1 FROM gallery_halls WHERE code=?", (hall,)).fetchone():
        raise BusinessError("Clue hall refers to an unknown exhibition hall", 404, code="unknown_hall")
    if not region_supplied or not hall_supplied:
        guessed_region, guessed_hall = extract_scope(clue_text, conn)
        if not region_supplied:
            region = guessed_region
        if not hall_supplied:
            hall = guessed_hall
    evidence_ref = _identifier(pick(body, "source_ref", "evidence_ref", "evidence", "source"), "evidence_ref")
    mineral = _identifier(pick(body, "mineral", "mineral_code"), "mineral")
    if mineral is not None and not conn.execute("SELECT 1 FROM mineral_species WHERE code=?", (mineral,)).fetchone():
        raise BusinessError("Clue mineral is not a registered identification", 404, code="unknown_mineral")
    reason = pick(body, "reason", "withdraw_reason", "note", "review_note")
    reason = types.name(reason, "reason", lo=1, hi=200) if reason is not None else None
    return {
        "request_id": ref,
        "clue_id": clue_id,
        "station": station,
        "clue_text": clue_text,
        "region": region,
        "hall": hall,
        "evidence_ref": evidence_ref,
        "mineral": mineral,
        "reason": reason,
        "created_by": role,
    }


def clue_payload_fingerprint(clue):
    content = {key: clue[key] for key in (
        "request_id", "station", "clue_text", "region", "hall", "evidence_ref", "mineral",
    )}
    return sha256(canonical(content).encode()).hexdigest()


def row_to_clue(row):
    return {
        "region": row["region"],
        "hall": row["hall_scope"],
        "evidence_ref": row["evidence_ref"],
        "mineral": row["mineral"],
    }


def evidence_entries(stored):
    """The mineral-bearing lexical evidence frozen in the original receipt."""
    entries = []
    resolution = stored.get("resolution") or {}
    for span in resolution.get("spans", []):
        for entry in span.get("entries", []):
            if entry.get("mineral"):
                entries.append(entry)
    return entries


def entry_identity(entry):
    return (entry.get("source_ref"), entry.get("label"), entry.get("region"),
            entry.get("hall"), entry.get("mineral"))


def scope_compatible(evidence_region, evidence_hall, region, hall):
    return (
        evidence_region == "GLOBAL" or region == "GLOBAL" or evidence_region == region
    ) and (
        evidence_hall == "ALL" or hall == "ALL" or evidence_hall == hall
    )


def admissible_entries(entries, clue):
    """Single evidence rows that can support every dimension of one clue."""
    result = list(entries)
    if clue.get("evidence_ref"):
        result = [entry for entry in result if entry.get("source_ref") == clue["evidence_ref"]]
    if clue.get("mineral"):
        result = [entry for entry in result if entry.get("mineral") == clue["mineral"]]
    if clue.get("region") != "GLOBAL" or clue.get("hall") != "ALL":
        result = [
            entry for entry in result
            if scope_compatible(entry.get("region", "GLOBAL"), entry.get("hall", "ALL"),
                                clue.get("region", "GLOBAL"), clue.get("hall", "ALL"))
        ]
    return result


def intersect_entries(left, right):
    right_ids = {entry_identity(entry) for entry in right}
    return [entry for entry in left if entry_identity(entry) in right_ids]


def clue_is_constraining(clue):
    return bool(
        clue.get("evidence_ref") or clue.get("mineral")
        or clue.get("region") != "GLOBAL" or clue.get("hall") != "ALL"
    )


def evidence_summary(entries):
    return [
        {
            "source_ref": entry.get("source_ref"),
            "label": entry.get("label"),
            "mineral": entry.get("mineral"),
            "region": entry.get("region"),
            "hall": entry.get("hall"),
            "route": entry.get("route"),
        }
        for entry in entries
    ]


def ungrounded_error(clue, entries):
    wanted = []
    if clue.get("region") != "GLOBAL":
        wanted.append(f"region={clue['region']}")
    if clue.get("hall") != "ALL":
        wanted.append(f"hall={clue['hall']}")
    if clue.get("evidence_ref"):
        wanted.append(f"source_ref={clue['evidence_ref']}")
    if clue.get("mineral"):
        wanted.append(f"mineral={clue['mineral']}")
    available = "; ".join(
        f"{e.get('source_ref') or e.get('label')}: {e.get('mineral')} "
        f"[{e.get('region')}/{e.get('hall')}]" for e in entries
    ) or "none"
    return BusinessError(
        "Clue is not backed by one word-meaning evidence row of the original lookup "
        f"({', '.join(wanted) or 'no scope'}). Available evidence: {available}",
        409, code="clue_ungrounded",
    )


def conflict_error(active_rows, entries, new_clue, new_grounded):
    new_owners = {entry["mineral"] for entry in new_grounded}
    for row in active_rows:
        old_grounded = admissible_entries(entries, row_to_clue(row))
        old_owners = {entry["mineral"] for entry in old_grounded}
        if not (old_owners & new_owners):
            old_scope = f"{row['region']}/{row['hall_scope']}"
            new_scope = f"{new_clue['region']}/{new_clue['hall']}"
            return BusinessError(
                "Workstation clues conflict and the submission is returned: "
                f"active clue {row['clue_id']} from station '{row['station']}' is supported by "
                f"{sorted(old_owners) or 'the original candidates'} at [{old_scope}] "
                f"via {row['evidence_ref'] or 'scope evidence'}; the new clue "
                f"{new_clue.get('clue_id') or '(auto-id)'} from station '{new_clue['station']}' "
                f"is supported by {sorted(new_owners) or 'the original candidates'} at [{new_scope}] "
                f"via {new_clue['evidence_ref'] or 'scope evidence'}. No single lexical evidence "
                "row satisfies both clues, so the new clue was not recorded.",
                409, code="clue_conflict",
            )
    return BusinessError(
        "Workstation clues conflict with the currently accepted clues; no single word-meaning "
        "evidence row satisfies the combined scope, so the submission is returned with its reason.",
        409, code="clue_conflict",
    )


def allocate_clue_id(conn):
    for _ in range(12):
        candidate = "CLUE-" + sha256(os.urandom(16) + str(time.time_ns()).encode()).hexdigest()[:10].upper()
        if not conn.execute("SELECT 1 FROM visitor_clues WHERE clue_id=?", (candidate,)).fetchone():
            return candidate
    raise BusinessError("Could not allocate a unique clue identifier", 500, code="clue_id")


def clue_dict(conn, clue_id):
    row = conn.execute("SELECT * FROM visitor_clues WHERE clue_id=?", (clue_id,)).fetchone()
    if row is None:
        raise BusinessError("Clue not found", 404, code="clue_not_found")
    return dict(row)


def enrich_clue(row, entries):
    clue = dict(row)
    grounded = admissible_entries(entries, row_to_clue(row))
    clue["supported_owners"] = sorted({entry["mineral"] for entry in grounded if entry.get("mineral")})
    clue["grounded_evidence"] = evidence_summary(grounded)
    return clue


def build_dossier(conn, request_id=None, *, lookup_row=None, stored=None):
    if lookup_row is None:
        lookup_row = read_log(conn, request_id)
        if lookup_row is None:
            raise BusinessError("Clue session needs a recorded visitor search receipt", 404,
                                code="search_receipt")
    if request_id is None:
        request_id = lookup_row["request_id"]
    if stored is None:
        stored = json.loads(lookup_row["canonical_result"])
    clue_rows = conn.execute(
        "SELECT * FROM visitor_clues WHERE request_id=? ORDER BY rowid", (request_id,),
    ).fetchall()
    entries = evidence_entries(stored)
    original_owners = sorted(stored.get("resolution", {}).get("owners", []))
    original_options = stored.get("mineral_options") or visitor_search.title_for(conn, original_owners)

    active_rows = [row for row in clue_rows if row["status"] == "active"]
    joint = list(entries)
    for row in active_rows:
        joint = intersect_entries(joint, admissible_entries(entries, row_to_clue(row)))
    current_owners = sorted({entry["mineral"] for entry in joint if entry.get("mineral")})
    if not current_owners:
        # No constrained evidence survives (only possible if the receipt had no
        # mineral candidates); fall back to the frozen original candidate set.
        current_owners = list(original_owners)

    candidate_rows = visitor_search.title_for(conn, current_owners)

    judgment = {
        "state": stored.get("state", "unlisted"),
        "owners": current_owners,
        "candidates": candidate_rows,
        "hits": [],
        "availability": {"display": 0, "held": 0, "stored": 0, "hall_closed": 0},
        "catalog_sequence": catalog.snapshot(conn),
        "context": {"region": "GLOBAL", "hall": "ALL"},
        "cabinet_checked": False,
        "evidence": evidence_summary(joint),
        "message": "",
    }

    if not original_owners:
        judgment["state"] = "unlisted"
        judgment["message"] = "The original common-name lookup did not identify a mineral; no cabinet can be checked."
    elif len(current_owners) > 1:
        judgment["state"] = "ambiguous"
        judgment["message"] = (
            "More than one mineral remains among the original candidates; add a clue whose "
            "region and hall are supported by one same word-meaning evidence row."
        )
    else:
        # Exactly one mineral: only now query the current cabinet projection.
        supporting = [
            entry for entry in joint
            if entry.get("mineral") == current_owners[0]
            and all(scope_compatible(
                entry.get("region", "GLOBAL"), entry.get("hall", "ALL"),
                row["region"], row["hall_scope"],
            ) for row in active_rows)
        ]
        hall_values = {entry.get("hall", "ALL") for entry in supporting if entry.get("hall", "ALL") != "ALL"}
        hall = next(iter(hall_values)) if len(hall_values) == 1 else "ALL"
        context = types.AliasScope("GLOBAL", hall)
        projection = visitor_search.project_displayed(
            conn, current_owners, context, CLUE_LIMIT, edition_id=lookup_row["edition"],
        )
        judgment.update({
            "state": projection["state"],
            "hits": projection["hits"],
            "availability": projection["availability"],
            "catalog_sequence": projection["catalog_sequence"],
            "context": {"region": "GLOBAL", "hall": hall},
            "cabinet_checked": True,
            "more_in_rotation": projection["more_in_rotation"],
        })
        mineral = candidate_rows[0] if candidate_rows else {"code": current_owners[0], "label": current_owners[0]}
        if projection["state"] == "not_on_display":
            availability = projection["availability"]
            if availability["hall_closed"]:
                reason = "its hall is currently closed"
            elif availability["held"]:
                reason = "the specimen is in a cabinet-to-cabinet transfer pending seal check"
            elif availability["stored"]:
                reason = "the specimen is in storage and not on an exhibition cabinet"
            else:
                reason = "no current display placement exists"
            judgment["message"] = (
                f"{mineral.get('label', current_owners[0])} is the only remaining mineral, "
                f"but it is not on display right now ({reason}); no cabinet direction is issued."
            )
        else:
            top = projection["hits"][0]
            judgment["message"] = (
                f"{mineral.get('label', current_owners[0])} is identified and currently shown at "
                f"{top['hall_title']} {top['cabinet']} ({top['accession']})."
            )

    current_edition = glossary.edition(conn)
    clues = [enrich_clue(row, entries) for row in clue_rows]
    dossier = {
        "request_id": request_id,
        "recorded_at": lookup_row["queried_at"],
        "edition": lookup_row["edition"],
        "current_edition": current_edition["id"],
        "edition_is_current": current_edition["id"] == lookup_row["edition"],
        "catalog_sequence": judgment["catalog_sequence"],
        "original_state": stored.get("state"),
        "original_candidates": original_options,
        "original_owners": original_owners,
        "original_resolution": stored.get("resolution"),
        "state": judgment["state"],
        "owners": current_owners,
        "candidates": candidate_rows,
        "hits": judgment["hits"],
        "availability": judgment["availability"],
        "cabinet_checked": judgment["cabinet_checked"],
        "context": judgment["context"],
        "message": judgment["message"],
        "current_judgment": judgment,
        "judgment": judgment,
        "clues": clues,
        "active_clues": [clue for clue in clues if clue["status"] == "active"],
        "withdrawn_clues": [clue for clue in clues if clue["status"] == "withdrawn"],
        "clue_count": len(clues),
        "active_count": len([row for row in clue_rows if row["status"] == "active"]),
    }
    return dossier


def add_clue(conn, body, role):
    clue = parse_clue_body(conn, body, role)
    lookup_row = read_log(conn, clue["request_id"])
    if lookup_row is None:
        raise BusinessError("Clue session needs a recorded visitor search receipt", 404,
                            code="search_receipt")
    stored = json.loads(lookup_row["canonical_result"])
    entries = evidence_entries(stored)

    if clue["clue_id"] is not None:
        previous = conn.execute(
            "SELECT * FROM visitor_clues WHERE request_id=? AND clue_id=?",
            (clue["request_id"], clue["clue_id"]),
        ).fetchone()
        if previous is not None:
            expected_fp = clue_payload_fingerprint(clue)
            if previous["payload_fingerprint"] != expected_fp:
                raise BusinessError(
                    "clue_id was already used for a different clue entry; retry the identical "
                    "original entry or choose a new clue id", 409, code="clue_identity",
                )
            # Retry of the original entry: return the stored clue exactly as it now
            # stands.  A withdrawn tombstone is never reactivated and no row is added.
            dossier = build_dossier(conn, lookup_row=lookup_row, stored=stored)
            stored_clue = enrich_clue(previous, entries)
            dossier["clue"] = stored_clue
            dossier["clue_id"] = previous["clue_id"]
            dossier["clue_status"] = previous["status"]
            dossier["idempotent"] = True
            dossier["restored"] = False
            return dossier

    grounded = admissible_entries(entries, clue)
    if clue_is_constraining(clue) and not grounded:
        raise ungrounded_error(clue, entries)

    active_rows = conn.execute(
        "SELECT * FROM visitor_clues WHERE request_id=? AND status='active' ORDER BY rowid",
        (clue["request_id"],),
    ).fetchall()
    joint_before = list(entries)
    for row in active_rows:
        joint_before = intersect_entries(joint_before, admissible_entries(entries, row_to_clue(row)))
    joint_after = intersect_entries(joint_before, grounded)
    if entries and not joint_after:
        raise conflict_error(active_rows, entries, clue, grounded)

    clue_id = clue["clue_id"] or allocate_clue_id(conn)
    fingerprint = clue_payload_fingerprint(clue)
    conn.execute(
        "INSERT INTO visitor_clues(clue_id,request_id,station,clue_text,region,hall_scope,"
        "evidence_ref,mineral,status,payload_fingerprint,created_by) "
        "VALUES (?,?,?,?,?,?,?,?, 'active', ?, ?)",
        (clue_id, clue["request_id"], clue["station"], clue["clue_text"], clue["region"],
         clue["hall"], clue["evidence_ref"], clue["mineral"], fingerprint, role),
    )
    dossier = build_dossier(conn, lookup_row=lookup_row, stored=stored)
    inserted = enrich_clue(conn.execute(
        "SELECT * FROM visitor_clues WHERE clue_id=?", (clue_id,),
    ).fetchone(), entries)
    dossier["clue"] = inserted
    dossier["clue_id"] = clue_id
    dossier["clue_status"] = "active"
    dossier["accepted"] = True
    dossier["idempotent"] = False
    return dossier


def withdraw_clue(conn, body, role):
    clue = parse_clue_body(conn, body, role, require_clue_id=True)
    row = conn.execute(
        "SELECT * FROM visitor_clues WHERE request_id=? AND clue_id=?",
        (clue["request_id"], clue["clue_id"]),
    ).fetchone()
    if row is None:
        raise BusinessError("The specified clue does not belong to this desk request", 404,
                            code="clue_not_found")
    if row["status"] != "withdrawn":
        conn.execute(
            "UPDATE visitor_clues SET status='withdrawn',withdrawn_by=?,"
            "withdrawn_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'),withdraw_reason=? "
            "WHERE clue_id=?",
            (role, clue["reason"], clue["clue_id"]),
        )
    dossier = build_dossier(conn, clue["request_id"])
    updated = conn.execute("SELECT * FROM visitor_clues WHERE clue_id=?", (clue["clue_id"],)).fetchone()
    updated_clue = enrich_clue(updated, evidence_entries(
        json.loads(read_log(conn, clue["request_id"])["canonical_result"]),
    ))
    dossier["clue"] = updated_clue
    dossier["clue_id"] = clue["clue_id"]
    dossier["clue_status"] = updated["status"]
    dossier["withdrawn"] = True
    dossier["already_withdrawn"] = row["status"] == "withdrawn"
    return dossier


def clarification(conn, body, _role):
    if not isinstance(body, dict):
        raise BusinessError("Command body must be an object", 400)
    ref = pick(body, "request_id", "request", "lookup", "lookup_ref", "request_ref")
    if ref is None:
        raise BusinessError("request_id is required to read the clarification", 422, code="fields")
    ref = types.identifier(ref, "request_id")
    return build_dossier(conn, ref)


def list_clues(conn, body, _role):
    if not isinstance(body, dict):
        raise BusinessError("Command body must be an object", 400)
    ref = types.identifier(pick(body, "request_id", "request", "lookup", "lookup_ref"), "request_id")
    lookup_row = read_log(conn, ref)
    if lookup_row is None:
        raise BusinessError("Clue session needs a recorded visitor search receipt", 404,
                            code="search_receipt")
    stored = json.loads(lookup_row["canonical_result"])
    entries = evidence_entries(stored)
    rows = conn.execute(
        "SELECT * FROM visitor_clues WHERE request_id=? ORDER BY rowid", (ref,),
    ).fetchall()
    clues = [enrich_clue(row, entries) for row in rows]
    return {
        "request_id": ref,
        "count": len(clues),
        "active_count": sum(clue["status"] == "active" for clue in clues),
        "clues": clues,
    }


def submit_clues(conn, body, role):
    """Merge a batch of workstation submissions in one transaction.

    Compatible clues are all recorded; incompatible items are returned per item
    with their code and reason while the compatible ones still persist.
    """
    if not isinstance(body, dict):
        raise BusinessError("Command body must be an object", 400)
    ref = pick(body, "request_id", "request", "lookup", "lookup_ref", "request_ref")
    if ref is None:
        raise BusinessError("request_id is required for a clue submission batch", 422, code="fields")
    ref = types.identifier(ref, "request_id")
    raw_clues = pick(body, "clues", "items", "entries", "submissions")
    if not isinstance(raw_clues, list) or not raw_clues:
        raise BusinessError("clues must be a non-empty list of clue objects", 422, code="fields")
    accepted = []
    rejected = []
    for index, item in enumerate(raw_clues):
        if not isinstance(item, dict):
            rejected.append({"index": index, "clue_id": None, "code": "fields",
                             "reason": "Each workstation submission must be a clue object"})
            continue
        item_body = {**item, "request_id": ref}
        try:
            result = add_clue(conn, item_body, role)
        except BusinessError as error:
            rejected.append({
                "index": index,
                "clue_id": pick(item, "clue_id", "clue", "id"),
                "station": pick(item, "station", "station_id", "workstation", "desk"),
                "code": error.code,
                "reason": str(error),
            })
        else:
            accepted.append(result["clue"])
    dossier = build_dossier(conn, ref)
    dossier.update({
        "accepted_clues": accepted,
        "rejected_clues": rejected,
        "accepted_count": len(accepted),
        "rejected_count": len(rejected),
        "batch": True,
    })
    return dossier
