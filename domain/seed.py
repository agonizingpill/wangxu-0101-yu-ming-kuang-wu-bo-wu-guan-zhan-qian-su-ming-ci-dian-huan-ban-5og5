"""Install initial minerals and signed mineral labels for the Jade Gallery."""
from runtime.errors import BusinessError
from domain import cabinet_catalog, custody_moves, glossary, handover, visitor_clues, visitor_ledger, visitor_search

CALCITE = "MIN-CALCITE"
FLUORITE = "MIN-FLUORITE"
QUARTZ = "MIN-QUARTZ"
FIRST = "GLOSS-01"
MAIN = "NORTH-HALL"


def as_species(code, label, system, group):
    return {"code": code, "label": label, "crystal_system": system, "group_label": group}


def claim(code, alias, mineral, source, region="GLOBAL", hall="ALL"):
    return {
        "edition": code, "alias": alias, "mineral": mineral, "source_ref": source,
        "wording_note": "Oral label checked against local accession notes", "region": region, "hall": hall,
    }


def approve_claim(conn, body):
    claimed = glossary.propose(conn, body, "operator")
    chosen = {key: body[key] for key in ("edition", "alias", "mineral", "region", "hall")}
    glossary.review(conn, {**chosen, "decision": "accepted", "review_note": "Record wording confirmed"}, "admin")
    return claimed


def seal(conn, code, predecessor, slip, label_check):
    fingerprint = handover.handover_check(conn, {"edition": code}, "admin")["preview_digest"]
    return handover.sign(conn, {
        "edition": code, "expected_current": predecessor, "seal_ref": slip,
        "label_check": label_check, "preview_digest": fingerprint,
    }, "admin")


def add_display(conn, accession, mineral, cabinet, source, year, condition):
    cabinet_catalog.add_specimen(conn, {
        "accession": accession, "mineral": mineral, "source_label": source,
        "loan_condition": condition, "acquisition_year": year,
    }, "admin")
    payload = {"move": f"MOVE-{accession}", "accession": accession, "from_cabinet": None,
               "to_cabinet": cabinet, "receipt": f"TAG-{accession}"}
    custody_moves.start(conn, payload, "operator")
    custody_moves.check(conn, {"move": payload["move"], "decision": "place", "receipt": payload["receipt"],
                               "note": "Original foil tag matches display plinth"}, "admin")


def seed(conn):
    if not conn.execute("SELECT 1 FROM glossary_editions WHERE id=?", (FIRST,)).fetchone():
        for values in ((CALCITE, "Calcite", "trigonal", "Carbonate"),
                       (FLUORITE, "Fluorite", "cubic", "Halide"),
                       (QUARTZ, "Quartz", "trigonal", "Silicate")):
            cabinet_catalog.species(conn, as_species(*values), "admin")
        for code, title in ((MAIN, "North fine minerals"), ("STUDY", "Study room"), ("EAST-HALL", "East mineral hall")):
            cabinet_catalog.hall(conn, {"code": code, "title": title}, "admin")
        for code, hall, caption, slots in (
            ("CAB-A12", MAIN, "Fluorescent crystals", 2),
            ("CAB-E02", "EAST-HALL", "Crystal shapes", 2),
            ("CAB-S07", "STUDY", "Education specimens", 2),
            ("CAB-A20", MAIN, "New labels", 1),
        ):
            cabinet_catalog.cabinet(conn, {"code": code, "hall": hall, "caption": caption, "slots": slots}, "admin")
        add_display(conn, "JG-F01", FLUORITE, "CAB-A12", "Linden quarry", 1980, "permanent")
        add_display(conn, "JG-Q17", QUARTZ, "CAB-E02", "Cedar ridge", 1987, "borrowed")
        add_display(conn, "JG-C08", CALCITE, "CAB-S07", "Coastal teaching tray", 1993, "education")
        glossary.open_draft(conn, {"edition": FIRST, "title": "Autumn mineral labels", "predecessor": None}, "admin")
        for declaration in (
            claim(FIRST, "lamp crystal", FLUORITE, "FOLIO-S15"),
            claim(FIRST, "winter beam", QUARTZ, "FOLIO-Q18"),
            claim(FIRST, "glow spar", FLUORITE, "FOLIO-Y11", "RIDGE", MAIN),
            claim(FIRST, "glow spar", QUARTZ, "FOLIO-Y12", "COAST", "EAST-HALL"),
            claim(FIRST, "钟乳石", CALCITE, "FOLIO-C09", "GLOBAL", "STUDY"),
        ):
            approve_claim(conn, declaration)
        seal(conn, FIRST, None, "SEAL-GL01", "LABEL-CHECK-01")
    return {"initial_glossary": FIRST}


def demo(conn):
    before = visitor_ledger.run_lookup(conn, {"request_id": "ASK-01", "query": "Where is lamp crystal?"}, "viewer")
    edition = "GLOSS-02"
    glossary.open_draft(conn, {"edition": edition, "title": "Winter mineral labels", "predecessor": FIRST}, "admin")
    glossary.review(conn, {"edition": edition, "alias": "lamp crystal", "mineral": FLUORITE,
                           "decision": "removed", "review_note": "Physical jacket wording has changed"}, "admin")
    approve_claim(conn, claim(edition, "rainbow lamp", FLUORITE, "FOLIO-P22"))
    paired = visitor_search.compare_search(conn, {"query": "lamp crystal", "draft": edition}, "operator")
    released = seal(conn, edition, FIRST, "SEAL-GL02", "LABEL-CHECK-02")
    try:
        visitor_ledger.confirm_hit(conn, {"request_id": "ASK-01", "accession": "JG-F01", "slip_ref": "GO-OLD"}, "operator")
    except BusinessError as rejection:
        stale = rejection.code
    else:
        raise RuntimeError("Previous label receipt unexpectedly produced directions")
    move = {"move": "MOVE-FL-2", "accession": "JG-F01", "from_cabinet": "CAB-A12",
            "to_cabinet": "CAB-A20", "receipt": "TRANSFER-FL"}
    custody_moves.start(conn, move, "operator")
    held = visitor_search.preview(conn, {"query": "rainbow lamp"}, "viewer")
    custody_moves.check(conn, {"move": move["move"], "receipt": move["receipt"],
                               "decision": "place", "note": "Seal on cabinet label authenticated"}, "admin")
    after = visitor_ledger.run_lookup(conn, {"request_id": "ASK-02", "query": "rainbow lamp"}, "viewer")
    directions = visitor_ledger.confirm_hit(
        conn, {"request_id": "ASK-02", "accession": "JG-F01", "slip_ref": "GO-FLUORITE"}, "operator",
    )
    clue_session = demo_clue_session(conn)
    return {
        "old_hit": before["hits"][0]["cabinet"], "preview_effect": paired["display_consequences"],
        "signed_edition": released["edition"]["id"], "old_receipt_rejected": stale,
        "temporary_custody": held["state"], "new_hit": after["hits"][0]["cabinet"],
        "signed_directions": directions["slip"]["slip_ref"],
        "clue_session": clue_session,
    }


def demo_clue_session(conn):
    """Glow spar has two scoped owners; clues narrow, conflict, withdraw and retry."""
    original = visitor_ledger.run_lookup(
        conn, {"request_id": "ASK-CLUE", "query": "glow spar"}, "viewer",
    )
    ridge_body = {
        "request_id": "ASK-CLUE", "clue_id": "CLUE-DEMO-RIDGE", "station": "STATION-NORTH",
        "text": "访客补句：这块是在山脊北厅的展柜看到的", "region": "RIDGE", "hall": "NORTH-HALL",
    }
    ridge = visitor_clues.add_clue(conn, ridge_body, "operator")
    conflict_code = None
    try:
        visitor_clues.add_clue(conn, {
            "request_id": "ASK-CLUE", "clue_id": "CLUE-DEMO-COAST", "station": "STATION-EAST",
            "region": "COAST", "hall": "EAST-HALL",
        }, "operator")
    except BusinessError as rejection:
        conflict_code = rejection.code
    withdrawn = visitor_clues.withdraw_clue(
        conn, {"request_id": "ASK-CLUE", "clue_id": "CLUE-DEMO-RIDGE",
               "reason": "访客改口，撤回山脊北厅线索"}, "operator",
    )
    retry = visitor_clues.add_clue(conn, dict(ridge_body), "operator")
    view = visitor_clues.clarification(conn, {"request_id": "ASK-CLUE"}, "viewer")
    return {
        "original_state": original["state"],
        "original_owners": original["resolution"]["owners"],
        "ridge_judgment": {
            "state": ridge["state"], "owners": ridge["owners"],
            "cabinet": ridge["hits"][0]["cabinet"] if ridge["hits"] else None,
        },
        "conflicting_workstation_submission": conflict_code,
        "after_withdrawal": {"state": withdrawn["state"], "owners": withdrawn["owners"]},
        "retry_keeps_withdrawn_tombstone": retry.get("idempotent") is True
        and retry["clue"]["status"] == "withdrawn",
        "clarification": {
            "original_candidates": [c["code"] for c in view["original_candidates"]],
            "current_judgment_owners": view["current_judgment"]["owners"],
            "clue_records": view["clue_count"],
        },
    }
