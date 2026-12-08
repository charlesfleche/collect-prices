-- The store of each observation (review m8 B1). The adapter takes it from the
-- answer when the answer shows it (Metro userStoreId, IGA storeId), else from the
-- request (PC Express storeId). NULL: a source with one store and no store id
-- (Avril, the manual visits) or an observation from before this migration.

ALTER TABLE observations ADD COLUMN store_id TEXT;
