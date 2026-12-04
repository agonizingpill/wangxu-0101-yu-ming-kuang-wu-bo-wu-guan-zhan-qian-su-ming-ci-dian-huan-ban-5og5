"""Visitor clue sessions: re-search from the original candidates with evidence
backing, per-clue withdrawal, two-workstation merge/conflict and clarification."""
import threading

from runtime.dispatch import invoke
from runtime.errors import BusinessError
from runtime.storage import transaction

from tests import GalleryTest

FLUORITE = "MIN-FLUORITE"
QUARTZ = "MIN-QUARTZ"


class ClueSessionTests(GalleryTest):
    def glow(self, ref="ASK-GLOW", query="glow spar", role="viewer"):
        return self.command("search", {"request_id": ref, "query": query}, role)

    def add_clue(self, ref, clue_id, role="operator", **scope):
        body = {"request_id": ref, "clue_id": clue_id}
        body.update(scope)
        return self.command("add-clue", body, role)

    def withdraw(self, ref, clue_id, role="operator", reason=None):
        body = {"request_id": ref, "clue_id": clue_id}
        if reason is not None:
            body["reason"] = reason
        return self.command("withdraw-clue", body, role)

    def clarify(self, ref="ASK-GLOW", role="viewer", command="clarify"):
        return self.command(command, {"request_id": ref}, role)

    def clue_rows(self, ref):
        with transaction(self.path, write=False) as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM visitor_clues WHERE request_id=? ORDER BY rowid", (ref,),
            )]

    def clue_count(self, ref):
        return len(self.clue_rows(ref))

    # ---- original candidates and the clarification interface -----------------

    def test_clarification_reports_original_candidates_and_current_judgment(self):
        original = self.glow()
        self.assertEqual(original["state"], "ambiguous")
        self.assertEqual(set(original["resolution"]["owners"]), {FLUORITE, QUARTZ})

        view = self.clarify()
        self.assertEqual({c["code"] for c in view["original_candidates"]}, {FLUORITE, QUARTZ})
        self.assertEqual(view["original_owners"], [FLUORITE, QUARTZ])
        self.assertEqual(view["original_state"], "ambiguous")
        self.assertEqual(view["current_judgment"]["owners"], [FLUORITE, QUARTZ])
        self.assertEqual(view["state"], "ambiguous")
        self.assertFalse(view["cabinet_checked"])
        self.assertEqual(view["hits"], [])
        self.assertEqual(view["clues"], [])

        # Read-only aliases reach the same clarification dossier.
        for command in ("read-clarification", "clarify-search", "clue-status"):
            alias = self.clarify(command=command)
            self.assertEqual(alias["request_id"], "ASK-GLOW")
            self.assertEqual({c["code"] for c in alias["original_candidates"]}, {FLUORITE, QUARTZ})

        listing = self.command("list-clues", {"request_id": "ASK-GLOW"}, "viewer")
        self.assertEqual(listing["count"], 0)

    def test_clue_requires_a_recorded_lookup(self):
        self.rejected("add-clue", {
            "request_id": "ASK-MISSING", "clue_id": "C1", "region": "RIDGE", "hall": "NORTH-HALL",
        }, role="operator", status=404, code="search_receipt")
        self.rejected("clarify", {"request_id": "ASK-MISSING"}, role="viewer",
                      status=404, code="search_receipt")
        self.glow()
        self.rejected("withdraw-clue", {"request_id": "ASK-GLOW", "clue_id": "NOPE"},
                      role="operator", status=404, code="clue_not_found")
        self.rejected("add-clue", {
            "request_id": "ASK-GLOW", "clue_id": "C-BAD-HALL", "hall": "NO-HALL",
        }, role="operator", status=404, code="unknown_hall")

    # ---- same evidence row for region and hall --------------------------------

    def test_single_evidence_scope_narrows_to_one_mineral_and_current_cabinet(self):
        self.glow()
        out = self.add_clue(
            "ASK-GLOW", "C-RIDGE", station="STATION-A",
            text="访客补充：在山脊北厅的展柜看到", region="RIDGE", hall="NORTH-HALL",
        )
        self.assertEqual(out["state"], "hit")
        self.assertEqual(out["owners"], [FLUORITE])
        self.assertTrue(out["cabinet_checked"])
        self.assertEqual([h["accession"] for h in out["hits"]], ["JG-F01"])
        self.assertEqual(out["hits"][0]["cabinet"], "CAB-A12")
        self.assertEqual(out["clue"]["status"], "active")
        self.assertEqual(out["clue"]["supported_owners"], [FLUORITE])
        self.assertEqual(out["clue"]["grounded_evidence"][0]["source_ref"], "FOLIO-Y11")

        view = self.clarify()
        self.assertEqual(view["current_judgment"]["state"], "hit")
        self.assertEqual(view["current_judgment"]["hits"][0]["cabinet"], "CAB-A12")
        # The original candidate set is preserved unchanged beside the narrowing.
        self.assertEqual({c["code"] for c in view["original_candidates"]}, {FLUORITE, QUARTZ})
        self.assertEqual(view["active_count"], 1)

    def test_region_and_hall_combination_needs_one_shared_evidence_row(self):
        self.glow()
        # RIDGE is owned by the NORTH-HALL claim and EAST-HALL by the COAST claim;
        # stitching the two dimensions across rows has no single evidence support.
        self.rejected("add-clue", {
            "request_id": "ASK-GLOW", "clue_id": "C-MIX-1",
            "region": "RIDGE", "hall": "EAST-HALL",
        }, role="operator", code="clue_ungrounded")
        self.rejected("add-clue", {
            "request_id": "ASK-GLOW", "clue_id": "C-MIX-2",
            "region": "COAST", "hall": "NORTH-HALL",
        }, role="operator", code="clue_ungrounded")
        self.assertEqual(self.clue_count("ASK-GLOW"), 0)

        # A Chinese sentence carrying both hints is parsed to the same single row.
        sentence = self.add_clue("ASK-GLOW", "C-CN", text="访客说标本就在山脊北厅那个柜子里")
        self.assertEqual(sentence["owners"], [FLUORITE])
        self.assertEqual(sentence["hits"][0]["cabinet"], "CAB-A12")

        # Explicit citation of one evidence card grounds the clue directly, on a
        # fresh lookup so it is not combined with the ridge clue above.
        self.glow("ASK-REF")
        coast = self.add_clue("ASK-REF", "C-REF", evidence_ref="FOLIO-Y12")
        self.assertEqual(coast["owners"], [QUARTZ])
        self.assertEqual(coast["hits"][0]["accession"], "JG-Q17")
        self.rejected("add-clue", {
            "request_id": "ASK-REF", "clue_id": "C-BAD-REF", "evidence_ref": "FOLIO-NOPE",
        }, role="operator", code="clue_ungrounded")

    def test_clue_cannot_introduce_mineral_outside_original_candidates(self):
        self.command("search", {"request_id": "ASK-LAMP", "query": "lamp crystal"}, "viewer")
        view = self.clarify("ASK-LAMP")
        self.assertEqual(view["original_owners"], [FLUORITE])
        # The lamp-crystal claim is GLOBAL/ALL, so any hall context stays grounded
        # in that one evidence row and keeps the original Fluorite candidate.
        global_clue = self.add_clue("ASK-LAMP", "C-CTX", region="COAST", hall="EAST-HALL")
        self.assertEqual(global_clue["owners"], [FLUORITE])
        self.assertEqual(global_clue["hits"][0]["accession"], "JG-F01")
        # Asserting Quartz through this lookup has no supporting evidence.
        self.rejected("add-clue", {
            "request_id": "ASK-LAMP", "clue_id": "C-Q", "mineral": QUARTZ,
        }, role="operator", code="clue_ungrounded")

    # ---- withdrawal restores excluded candidates ------------------------------

    def test_withdraw_specific_clue_returns_the_candidates_it_excluded(self):
        self.glow("ASK-W")
        self.add_clue("ASK-W", "C-R", station="A", region="RIDGE", hall="NORTH-HALL")
        narrowed = self.clarify("ASK-W")
        self.assertEqual(narrowed["owners"], [FLUORITE])

        withdrawn = self.withdraw("ASK-W", "C-R", reason="访客改口，撤回北厅线索")
        self.assertTrue(withdrawn["withdrawn"])
        self.assertEqual(withdrawn["clue"]["status"], "withdrawn")
        self.assertEqual(withdrawn["state"], "ambiguous")
        self.assertEqual(set(withdrawn["owners"]), {FLUORITE, QUARTZ})
        self.assertEqual(withdrawn["hits"], [])

        view = self.clarify("ASK-W")
        self.assertEqual([c["clue_id"] for c in view["withdrawn_clues"]], ["C-R"])
        self.assertEqual(view["active_clues"], [])
        # The tombstone row is retained for retry semantics.
        self.assertEqual(self.clue_count("ASK-W"), 1)

    def test_withdrawing_one_of_compatible_clues_keeps_the_other(self):
        self.glow("ASK-W2")
        self.add_clue("ASK-W2", "C-R1", station="A", region="RIDGE", hall="NORTH-HALL")
        self.add_clue("ASK-W2", "C-R2", station="B", region="RIDGE", hall="NORTH-HALL")
        self.assertEqual(self.clarify("ASK-W2")["active_count"], 2)

        self.withdraw("ASK-W2", "C-R1")
        still = self.clarify("ASK-W2")
        self.assertEqual(still["state"], "hit")
        self.assertEqual(still["owners"], [FLUORITE])
        self.assertEqual([c["clue_id"] for c in still["active_clues"]], ["C-R2"])

        self.withdraw("ASK-W2", "C-R2")
        reopened = self.clarify("ASK-W2")
        self.assertEqual(reopened["state"], "ambiguous")
        self.assertEqual(set(reopened["owners"]), {FLUORITE, QUARTZ})

    def test_withdraw_unknown_clue_is_refused(self):
        self.glow("ASK-W3")
        self.rejected("withdraw-clue", {"request_id": "ASK-W3", "clue_id": "GONE"},
                      role="operator", status=404, code="clue_not_found")

    # ---- two workstations: merge or return with a reason ----------------------

    def test_conflicting_station_clue_is_returned_with_clear_reason(self):
        self.glow("ASK-DUAL")
        self.add_clue("ASK-DUAL", "C-A", station="DESK-A",
                      region="RIDGE", hall="NORTH-HALL")
        detail = self.rejected("add-clue", {
            "request_id": "ASK-DUAL", "clue_id": "C-B", "station": "DESK-B",
            "region": "COAST", "hall": "EAST-HALL",
        }, role="operator", code="clue_conflict")
        for fragment in ("C-A", "C-B", "DESK-A", "DESK-B", "RIDGE", "NORTH-HALL",
                        "COAST", "EAST-HALL", FLUORITE, QUARTZ):
            self.assertIn(fragment, detail)
        self.assertEqual(self.clue_count("ASK-DUAL"), 1)
        view = self.clarify("ASK-DUAL")
        self.assertEqual(view["owners"], [FLUORITE])
        self.assertEqual([c["clue_id"] for c in view["active_clues"]], ["C-A"])

    def test_compatible_clues_from_two_stations_all_persist(self):
        self.glow("ASK-MERGE")
        self.add_clue("ASK-MERGE", "C-A", station="DESK-A",
                      region="RIDGE", hall="NORTH-HALL")
        merged = self.add_clue("ASK-MERGE", "C-B", station="DESK-B",
                               region="RIDGE", hall="NORTH-HALL")
        self.assertEqual(merged["accepted"], True)
        self.assertEqual(merged["active_count"], 2)
        self.assertEqual([c["clue_id"] for c in merged["active_clues"]], ["C-A", "C-B"])
        self.assertEqual(merged["state"], "hit")

    def test_concurrent_compatible_submissions_from_two_stations_both_land(self):
        self.glow("ASK-CONC-OK")
        errors = []

        def submit(cid, station):
            try:
                invoke("add-clue", {
                    "request_id": "ASK-CONC-OK", "clue_id": cid, "station": station,
                    "region": "RIDGE", "hall": "NORTH-HALL",
                }, "operator", self.path)
            except BusinessError as error:  # pragma: no cover - asserted below
                errors.append((cid, error.code))

        threads = [threading.Thread(target=submit, args=(f"CC-{i}", f"ST-{i}")) for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(self.clue_count("ASK-CONC-OK"), 4)
        view = self.clarify("ASK-CONC-OK")
        self.assertEqual(view["active_count"], 4)
        self.assertEqual(view["owners"], [FLUORITE])

    def test_concurrent_conflicting_submissions_one_wins_one_returned(self):
        self.glow("ASK-CONC-X")
        barrier = threading.Barrier(2)
        outcomes = []

        def submit(cid, region, hall):
            barrier.wait()
            try:
                invoke("add-clue", {
                    "request_id": "ASK-CONC-X", "clue_id": cid, "station": f"ST-{cid}",
                    "region": region, "hall": hall,
                }, "operator", self.path)
                outcomes.append(("ok", cid))
            except BusinessError as error:
                outcomes.append(("rejected", cid, error.code))

        ridge = threading.Thread(target=submit, args=("CF-R", "RIDGE", "NORTH-HALL"))
        coast = threading.Thread(target=submit, args=("CF-K", "COAST", "EAST-HALL"))
        ridge.start()
        coast.start()
        ridge.join()
        coast.join()

        ok = [item for item in outcomes if item[0] == "ok"]
        bad = [item for item in outcomes if item[0] == "rejected"]
        self.assertEqual(len(ok), 1)
        self.assertEqual(len(bad), 1)
        self.assertEqual(bad[0][2], "clue_conflict")

        rows = self.clue_rows("ASK-CONC-X")
        winning = [row for row in rows if row["clue_id"].startswith("CF-")]
        self.assertEqual(len(winning), 1)
        winner = winning[0]
        expected = FLUORITE if winner["region"] == "RIDGE" else QUARTZ
        view = self.clarify("ASK-CONC-X")
        self.assertEqual(view["owners"], [expected])
        # The rejected workstation's clue left no record.
        self.assertEqual({row["clue_id"] for row in rows}, {ok[0][1]})

    def test_batch_submission_keeps_compatible_and_returns_conflicting_items(self):
        self.glow("ASK-BATCH")
        batch = self.command("submit-clues", {"request_id": "ASK-BATCH", "clues": [
            {"clue_id": "B1", "station": "DESK-A", "region": "RIDGE", "hall": "NORTH-HALL"},
            {"clue_id": "B2", "station": "DESK-B", "region": "COAST", "hall": "EAST-HALL"},
            {"clue_id": "B3", "station": "DESK-A", "region": "RIDGE", "hall": "NORTH-HALL"},
        ]}, "operator")
        self.assertEqual(batch["accepted_count"], 2)
        self.assertEqual(sorted(c["clue_id"] for c in batch["accepted_clues"]), ["B1", "B3"])
        self.assertEqual(batch["rejected_count"], 1)
        rejected = batch["rejected_clues"][0]
        self.assertEqual(rejected["clue_id"], "B2")
        self.assertEqual(rejected["code"], "clue_conflict")
        self.assertIn("COAST", rejected["reason"])
        self.assertEqual(self.clue_count("ASK-BATCH"), 2)
        self.assertEqual(batch["state"], "hit")
        self.assertEqual(batch["owners"], [FLUORITE])

    # ---- retry after withdrawal: no restore, no new record -------------------

    def test_retry_original_entry_after_withdrawal_keeps_tombstone(self):
        self.glow("ASK-RETRY")
        body = {"request_id": "ASK-RETRY", "clue_id": "C1", "station": "A",
                "region": "RIDGE", "hall": "NORTH-HALL"}
        first = self.command("add-clue", body, "operator")
        self.assertEqual(first["clue"]["status"], "active")
        self.withdraw("ASK-RETRY", "C1")

        retry = self.command("add-clue", dict(body), "operator")
        self.assertTrue(retry["idempotent"])
        self.assertFalse(retry.get("restored", False))
        self.assertEqual(retry["clue"]["status"], "withdrawn")
        self.assertEqual(self.clue_count("ASK-RETRY"), 1)

        view = self.clarify("ASK-RETRY")
        self.assertEqual(view["state"], "ambiguous")
        self.assertEqual(view["withdrawn_clues"][0]["clue_id"], "C1")

        # Same stable id with different content is an identity conflict, not a new row.
        self.rejected("add-clue", {**body, "region": "COAST", "hall": "EAST-HALL"},
                      role="operator", code="clue_identity")
        self.assertEqual(self.clue_count("ASK-RETRY"), 1)

    def test_idempotency_key_replay_after_withdrawal_does_not_restore_clue(self):
        self.glow("ASK-KEY")
        body = {"request_id": "ASK-KEY", "clue_id": "C-K", "region": "RIDGE", "hall": "NORTH-HALL"}
        first = self.command("add-clue", body, "operator", key="CLUE-KEY-1")
        self.assertEqual(first["clue"]["status"], "active")
        self.withdraw("ASK-KEY", "C-K")

        replay = self.command("add-clue", dict(body), "operator", key="CLUE-KEY-1")
        self.assertEqual(replay["clue"]["clue_id"], "C-K")
        # The stored reply is the original success; the committed clue stays withdrawn.
        view = self.clarify("ASK-KEY")
        self.assertEqual(view["withdrawn_clues"][0]["status"], "withdrawn")
        self.assertEqual(self.clue_count("ASK-KEY"), 1)

        with self.assertRaises(BusinessError) as caught:
            self.command("add-clue", {**body, "station": "CHANGED"}, "operator", key="CLUE-KEY-1")
        self.assertEqual(caught.exception.status, 409)

    def test_retrying_original_search_after_withdrawal_is_stable(self):
        ref = "ASK-RESEARCH"
        opening = self.glow(ref)
        self.add_clue(ref, "C1", region="RIDGE", hall="NORTH-HALL")
        self.withdraw(ref, "C1")

        replay = self.glow(ref)
        self.assertEqual(replay, opening)
        self.assertEqual(self.count("label_lookups"), 1)
        rows = self.clue_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "withdrawn")
        self.assertEqual(self.clarify(ref)["state"], "ambiguous")

    # ---- cabinet is queried only for the unique survivor, and live ------------

    def test_unique_mineral_follows_current_cabinet_after_move(self):
        self.glow("ASK-MOVE")
        self.add_clue("ASK-MOVE", "C-R", region="RIDGE", hall="NORTH-HALL")
        self.assertEqual(self.clarify("ASK-MOVE")["hits"][0]["cabinet"], "CAB-A12")

        move = self.move()  # JG-F01 CAB-A12 -> CAB-A20, enters transit
        in_transit = self.clarify("ASK-MOVE")
        self.assertEqual(in_transit["state"], "not_on_display")
        self.assertEqual(in_transit["hits"], [])
        self.assertEqual(in_transit["availability"]["held"], 1)
        self.assertIn("not on display", in_transit["message"])

        self.place(move)  # second desk seals and places at CAB-A20
        settled = self.clarify("ASK-MOVE")
        self.assertEqual(settled["state"], "hit")
        self.assertEqual(settled["hits"][0]["accession"], "JG-F01")
        self.assertEqual(settled["hits"][0]["cabinet"], "CAB-A20")

    def test_closed_hall_reports_not_on_display_plainly(self):
        self.glow("ASK-CLOSE")
        self.add_clue("ASK-CLOSE", "C-R", region="RIDGE", hall="NORTH-HALL")
        self.command("close-hall", {
            "hall": "NORTH-HALL", "ref": "CLOSE-CLUE-1",
            "note": "Aisle protection during relabel", "because_of": "WORK-CLUE",
        }, "operator")
        view = self.clarify("ASK-CLOSE")
        self.assertEqual(view["state"], "not_on_display")
        self.assertEqual(view["hits"], [])
        self.assertEqual(view["availability"]["hall_closed"], 1)
        self.assertIn("closed", view["message"])

    def test_stored_specimen_reports_not_on_display(self):
        self.glow("ASK-STORE")
        self.add_clue("ASK-STORE", "C-R", region="RIDGE", hall="NORTH-HALL")
        move = self.move(key="MOVE-STORE", receipt="TICKET-STORE")
        self.place(move, action="return", store=True)
        view = self.clarify("ASK-STORE")
        self.assertEqual(view["state"], "not_on_display")
        self.assertEqual(view["hits"], [])
        self.assertEqual(view["availability"]["stored"], 1)
        self.assertIn("storage", view["message"])

    # ---- roles ----------------------------------------------------------------

    def test_viewer_may_clarify_but_not_record_clues(self):
        self.glow("ASK-ROLE", role="viewer")
        self.assertEqual(self.clarify("ASK-ROLE", role="viewer")["state"], "ambiguous")
        self.rejected("add-clue", {
            "request_id": "ASK-ROLE", "clue_id": "C-X",
            "region": "RIDGE", "hall": "NORTH-HALL",
        }, role="viewer", status=403, code="forbidden")
        # The local test harness defaults to admin, which is a permitted desk role.
        admin_out = self.command("add-clue", {
            "request_id": "ASK-ROLE", "clue_id": "C-ADMIN",
            "region": "RIDGE", "hall": "NORTH-HALL",
        })
        self.assertEqual(admin_out["owners"], [FLUORITE])
