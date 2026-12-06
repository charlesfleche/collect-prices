-- The STATUS of a StatCan value ("E": use with caution), shown beside the price
-- (review m4-m5 N1). NULL: no flag.
ALTER TABLE benchmark_prices ADD COLUMN status TEXT;
