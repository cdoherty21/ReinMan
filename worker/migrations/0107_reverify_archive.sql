-- The first archive run (2026-12-01, document 1) verified its read-back against the D1
-- copy instead of the R2 object. Re-verify every object whose D1 copy is still kept.
-- No data is removed; only the verification timestamp is cleared.
UPDATE archive_objects SET verified_at = NULL WHERE d1_released_at IS NULL AND verified_at IS NOT NULL;
INSERT INTO archive_log (action, document_id, detail)
SELECT 'reverify', document_id, 'verification reset: earlier read-back used the D1 copy' FROM archive_objects
WHERE d1_released_at IS NULL AND verified_at IS NULL;
