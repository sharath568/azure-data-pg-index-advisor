-- q1: a customer's latest orders (account page)
SELECT id, status, total, created_at
FROM shop.orders WHERE customer_id = 4242
ORDER BY created_at DESC LIMIT 20;

-- q2: login lookup, case-insensitive email
SELECT id, tier FROM shop.customers WHERE lower(email) = 'user123456@example.com';

-- q3: pending orders older than a day (ops queue; ~2% of rows are pending)
SELECT id, customer_id, created_at
FROM shop.orders
WHERE status = 'pending' AND created_at < timestamptz '2025-11-30'
ORDER BY created_at LIMIT 100;

-- q4: who bought a product recently
SELECT o.customer_id, o.created_at
FROM shop.order_items i JOIN shop.orders o ON o.id = i.order_id
WHERE i.product_id = 777 AND o.created_at >= timestamptz '2025-11-01';

-- q5: daily revenue for one week
SELECT date_trunc('day', created_at) AS day, sum(total)
FROM shop.orders
WHERE created_at >= timestamptz '2025-10-01' AND created_at < timestamptz '2025-10-08'
GROUP BY 1 ORDER BY 1;

-- q6: cheapest products in a category
SELECT id, name, price FROM shop.products WHERE category = 'cat_7' ORDER BY price LIMIT 10;

-- q7: gold customers who signed up recently in one country
SELECT count(*) FROM shop.customers
WHERE country = 'DE' AND tier = 'gold' AND signup_date >= date '2025-06-01';

-- q8: shipped orders count (shipped is ~93% of rows: an index cannot help much)
SELECT count(*) FROM shop.orders WHERE status = 'shipped';
