-- The basket of each item: "nnfb", the Montreal Nutritious Food Basket (the main
-- comparison), or "extra", the items the owner added (data/reference/extra_basket.csv).
-- The items loaded so far all come from the NNFB file.
ALTER TABLE basket_items ADD COLUMN basket TEXT NOT NULL DEFAULT 'nnfb'
    CHECK (basket IN ('nnfb', 'extra'));
