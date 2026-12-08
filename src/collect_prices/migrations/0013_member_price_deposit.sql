-- Review m8 S2 and S3. A member or loyalty-card price (Metro&Moi, an IGA card
-- offer, PC Express memberOnlyPrice) is kept apart and is never the shelf price.
-- The container deposit ("Cons. 0,10 $/emb.") is kept apart and is never part of
-- the shelf price.

ALTER TABLE observations ADD COLUMN member_price_cents INTEGER
    CHECK (member_price_cents >= 0);
ALTER TABLE observations ADD COLUMN deposit_cents INTEGER CHECK (deposit_cents >= 0);
