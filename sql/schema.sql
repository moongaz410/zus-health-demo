-- schema.sql
--
-- A faithful DDL representation of the two Zus Health FHIR-relational table
-- families this demo maps into: `condition` and `allergy_intolerance`, plus
-- their `_code_coding` support tables. Column names, nullability, and the
-- enumerated values in the CHECK constraints are taken directly from Zus's
-- publicly published data dictionary:
--
--     https://docs.zushealth.com/docs/data-dictionary
--
-- This is written as PostgreSQL DDL. It is a representation of the documented
-- columns for this writing sample -- not Zus's actual physical schema. The
-- pipeline in ../pipeline/transform.py produces rows that populate exactly
-- these columns (see site/data/condition.json / allergy_intolerance.json),
-- and each row also carries the full FHIR R4 resource in `resource_json`.

-- ---------------------------------------------------------------------------
-- Minimal patient anchor (the UPID the other tables reference).
-- ---------------------------------------------------------------------------
CREATE TABLE patient (
    upid          TEXT PRIMARY KEY,
    display_name  TEXT
);

-- ---------------------------------------------------------------------------
-- condition
-- ---------------------------------------------------------------------------
CREATE TABLE condition (
    id                        UUID PRIMARY KEY,
    version                   TEXT        NOT NULL,
    last_updated              TIMESTAMPTZ,
    clinical_status           TEXT        NOT NULL
        CHECK (clinical_status IN ('active', 'inactive', 'resolved')),
    verification_status       TEXT        NOT NULL
        CHECK (verification_status IN
            ('unconfirmed', 'provisional', 'differential',
             'confirmed', 'refuted', 'entered-in-error')),
    condition_category_id     UUID,
    condition_code_id         UUID,
    code_cci                  TEXT,
    code_ccs                  TEXT,
    code_hcc                  TEXT,
    code_icd10cm              TEXT,
    code_snomed               TEXT,
    code_display              TEXT,
    category_loinc            TEXT,
    subject_patient_id        TEXT        REFERENCES patient (upid),
    encounter_id              UUID,
    onset                     TIMESTAMPTZ,
    abatement                 TIMESTAMPTZ,
    recorded_date             TIMESTAMPTZ,
    recorder_practitioner_id  UUID,
    asserter_practitioner_id  UUID,
    builder_id                TEXT        NOT NULL,
    upid                      TEXT        REFERENCES patient (upid),
    created_at                TIMESTAMPTZ,
    resource_json             JSONB       NOT NULL,
    data_source               TEXT        NOT NULL
);

-- One code group per condition, holding the individual codings (system/code/display).
CREATE TABLE condition_code_coding (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    condition_code_id   UUID NOT NULL,
    system              TEXT,
    code                TEXT,
    display             TEXT
);

-- ---------------------------------------------------------------------------
-- allergy_intolerance
-- ---------------------------------------------------------------------------
CREATE TABLE allergy_intolerance (
    id                            UUID PRIMARY KEY,
    version                       TEXT        NOT NULL,
    last_updated                  TIMESTAMPTZ,
    clinical_status               TEXT
        CHECK (clinical_status IN ('active', 'inactive', 'resolved')),
    verification_status           TEXT
        CHECK (verification_status IN
            ('unconfirmed', 'confirmed', 'refuted', 'entered-in-error')),
    type                          TEXT
        CHECK (type IN ('allergy', 'intolerance')),
    category                      TEXT
        CHECK (category IN ('food', 'medication', 'environment', 'biologic')),
    criticality                   TEXT
        CHECK (criticality IN ('low', 'high', 'unable-to-assess')),
    allergy_intolerance_code_id   UUID,
    patient_id                    TEXT      REFERENCES patient (upid),
    onset                         TIMESTAMPTZ,
    recorded_date                 TIMESTAMPTZ,
    last_occurrence               TIMESTAMPTZ,
    builder_id                    TEXT      NOT NULL,
    upid                          TEXT      REFERENCES patient (upid),
    created_at                    TIMESTAMPTZ,
    resource_json                 JSONB     NOT NULL,
    data_source                   TEXT      NOT NULL
);

CREATE TABLE allergy_intolerance_code_coding (
    id                            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    allergy_intolerance_code_id   UUID NOT NULL,
    system                        TEXT,
    code                          TEXT,
    display                       TEXT
);

-- ---------------------------------------------------------------------------
-- Indexes supporting the patient-aggregation and duplicate-detection queries
-- in queries.sql.
-- ---------------------------------------------------------------------------
CREATE INDEX idx_condition_upid            ON condition (upid);
CREATE INDEX idx_condition_source          ON condition (data_source);
CREATE INDEX idx_condition_code_group      ON condition_code_coding (condition_code_id);
CREATE INDEX idx_allergy_upid              ON allergy_intolerance (upid);
CREATE INDEX idx_allergy_source            ON allergy_intolerance (data_source);
CREATE INDEX idx_allergy_code_group        ON allergy_intolerance_code_coding (allergy_intolerance_code_id);
