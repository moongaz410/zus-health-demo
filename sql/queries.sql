-- queries.sql
--
-- The same validation, duplicate-detection, and feed-health logic that
-- pipeline/transform.py runs in Python, expressed in SQL against the schema in
-- schema.sql. Included to show the analysis is portable to the warehouse side
-- of an integration -- the pipeline flags issues at ingest time, and these
-- queries let an on-call engineer answer the same questions ad hoc in the DB.


-- ===========================================================================
-- 1. Cross-feed duplicate detection
--    Same patient + same code arriving from more than one data_source.
--    This is the SQL equivalent of the dedupe pass in transform.py. Note the
--    key is (upid, code) WITHOUT the coding system -- matching the documented
--    limitation: a condition coded ICD-10 in one feed and SNOMED in another
--    will NOT be caught here (see Adaeze Okonkwo's asthma in the demo data).
-- ===========================================================================
SELECT
    c.upid,
    cc.code,
    MAX(c.code_display)                       AS example_display,
    COUNT(DISTINCT c.data_source)             AS feed_count,
    STRING_AGG(DISTINCT c.data_source, ', ')  AS feeds,
    COUNT(*)                                  AS record_count
FROM condition c
JOIN condition_code_coding cc
    ON cc.condition_code_id = c.condition_code_id
WHERE c.upid IS NOT NULL
  AND cc.code IS NOT NULL
GROUP BY c.upid, cc.code
HAVING COUNT(DISTINCT c.data_source) > 1
ORDER BY feed_count DESC, c.upid;


-- Same, for allergy_intolerance.
SELECT
    a.upid,
    ac.code,
    COUNT(DISTINCT a.data_source)             AS feed_count,
    STRING_AGG(DISTINCT a.data_source, ', ')  AS feeds,
    COUNT(*)                                  AS record_count
FROM allergy_intolerance a
JOIN allergy_intolerance_code_coding ac
    ON ac.allergy_intolerance_code_id = a.allergy_intolerance_code_id
WHERE a.upid IS NOT NULL
  AND ac.code IS NOT NULL
GROUP BY a.upid, ac.code
HAVING COUNT(DISTINCT a.data_source) > 1;


-- ===========================================================================
-- 2. Validation: required-field failures
--    Records that would be rejected -- a code group with no usable code, or a
--    resource with no patient to attach to.
-- ===========================================================================
SELECT c.id, c.upid, 'condition_code_coding.code is blank' AS issue, c.data_source
FROM condition c
LEFT JOIN condition_code_coding cc
    ON cc.condition_code_id = c.condition_code_id
WHERE cc.code IS NULL OR cc.code = ''
UNION ALL
SELECT c.id, c.upid, 'missing upid', c.data_source
FROM condition c
WHERE c.upid IS NULL;


-- ===========================================================================
-- 3. Feed health: per-source volume + freshness
--    Backs the integration-health dashboard. `hours_behind_latest` is each
--    feed's lag against the newest message across all feeds; a large value is
--    the signal that a feed has gone quiet.
-- ===========================================================================
WITH activity AS (
    SELECT data_source, recorded_date FROM condition
    UNION ALL
    SELECT data_source, recorded_date FROM allergy_intolerance
)
SELECT
    data_source,
    COUNT(*)                                                          AS records,
    MAX(recorded_date)                                               AS last_received,
    ROUND(EXTRACT(EPOCH FROM (
        (SELECT MAX(recorded_date) FROM activity) - MAX(recorded_date)
    )) / 3600.0, 1)                                                  AS hours_behind_latest
FROM activity
GROUP BY data_source
ORDER BY records DESC;


-- ===========================================================================
-- 4. Aggregated patient view
--    The longitudinal, cross-feed record for one patient -- conditions and
--    allergies merged from every source, which is the whole point of Zus.
-- ===========================================================================
SELECT
    p.upid,
    p.display_name,
    'condition'                        AS resource_type,
    c.code_display                     AS display,
    COALESCE(c.code_icd10cm, c.code_snomed) AS code,
    c.clinical_status                  AS status,
    c.data_source
FROM patient p
JOIN condition c ON c.upid = p.upid
UNION ALL
SELECT
    p.upid,
    p.display_name,
    'allergy_intolerance',
    ac.display,
    ac.code,
    a.criticality,
    a.data_source
FROM patient p
JOIN allergy_intolerance a ON a.upid = p.upid
JOIN allergy_intolerance_code_coding ac
    ON ac.allergy_intolerance_code_id = a.allergy_intolerance_code_id
ORDER BY upid, resource_type, display;
