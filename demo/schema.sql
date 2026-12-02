-- Demo shop: 200k customers, 10k products, 1M orders, ~2.5M order items. Only primary keys exist.
-- Deterministic (setseed) so numbers are repeatable.
DROP SCHEMA IF EXISTS shop CASCADE;
CREATE SCHEMA shop;
SET search_path = shop, public;
SELECT setseed(0.42);

CREATE TABLE customers (
  id          bigint PRIMARY KEY,
  email       text NOT NULL,
  country     text NOT NULL,
  signup_date date NOT NULL,
  tier        text NOT NULL
);
INSERT INTO customers
SELECT g,
       'User' || g || '@Example.com',
       (ARRAY['US','US','US','IN','IN','DE','GB','BR','CA','JP'])[1 + (random()*9)::int],
       date '2019-01-01' + (random()*2500)::int,
       CASE WHEN random() < 0.03 THEN 'gold' ELSE 'standard' END
FROM generate_series(1, 200000) g;

CREATE TABLE products (
  id       bigint PRIMARY KEY,
  category text NOT NULL,
  price    numeric(10,2) NOT NULL,
  name     text NOT NULL
);
INSERT INTO products
SELECT g, 'cat_' || (g % 40), round((5 + random()*495)::numeric, 2), 'Product ' || g
FROM generate_series(1, 10000) g;

CREATE TABLE orders (
  id          bigint PRIMARY KEY,
  customer_id bigint NOT NULL REFERENCES customers(id),
  status      text NOT NULL,
  created_at  timestamptz NOT NULL,
  total       numeric(12,2) NOT NULL
);
-- created_at grows with id (append-only), status is skewed: ~2% pending, ~5% cancelled.
INSERT INTO orders
SELECT g,
       1 + (random()*199999)::int,
       CASE WHEN random() < 0.02 THEN 'pending'
            WHEN random() < 0.05 THEN 'cancelled'
            ELSE 'shipped' END,
       timestamptz '2024-01-01' + (g * interval '62 seconds'),
       round((10 + random()*990)::numeric, 2)
FROM generate_series(1, 1000000) g;

CREATE TABLE order_items (
  order_id   bigint NOT NULL REFERENCES orders(id),
  line_no    int    NOT NULL,
  product_id bigint NOT NULL REFERENCES products(id),
  qty        int    NOT NULL,
  PRIMARY KEY (order_id, line_no)
);
INSERT INTO order_items
SELECT o.id, l, 1 + (random()*9999)::int, 1 + (random()*4)::int
FROM orders o, generate_series(1, 1 + (o.id % 4)::int) l;

ANALYZE;
