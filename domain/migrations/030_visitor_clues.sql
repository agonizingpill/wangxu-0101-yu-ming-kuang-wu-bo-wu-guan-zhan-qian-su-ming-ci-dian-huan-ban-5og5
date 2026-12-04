-- Visitor-supplied clues attached to one recorded desk lookup.
-- A clue is one piece of evidence about which owner of a shared folk name applies.
-- Withdrawn clues stay as tombstones so a retried original entry is never restored
-- and never creates a second record for the same stable clue identity.
CREATE TABLE visitor_clues (
    clue_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL REFERENCES label_lookups(request_id),
    station TEXT NOT NULL,
    clue_text TEXT NOT NULL DEFAULT '',
    region TEXT NOT NULL DEFAULT 'GLOBAL',
    hall_scope TEXT NOT NULL DEFAULT 'ALL',
    evidence_ref TEXT,
    mineral TEXT REFERENCES mineral_species(code),
    status TEXT NOT NULL CHECK (status IN ('active','withdrawn')),
    payload_fingerprint TEXT NOT NULL CHECK (length(payload_fingerprint)=64),
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    withdrawn_by TEXT,
    withdrawn_at TEXT,
    withdraw_reason TEXT
);
CREATE INDEX visitor_clues_request_order ON visitor_clues(request_id);

-- Read-only compatibility names for direct ledger reads.
CREATE VIEW IF NOT EXISTS clues AS SELECT * FROM visitor_clues;
CREATE VIEW IF NOT EXISTS visitor_clue AS SELECT * FROM visitor_clues;
