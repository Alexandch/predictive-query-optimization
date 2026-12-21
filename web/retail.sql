-- Инвентаризация партии из 100 позиций. Корректируем только активные категории.
BEGIN ISOLATION LEVEL REPEATABLE READ, READ WRITE;

UPDATE retail.recounts AS line
SET quantity = line.quantity + 5
FROM retail.categories AS category
WHERE line.line_id BETWEEN 40501 AND 40600 AND category.group_id = line.group_id
  AND category.status = 'active';

-- Отменяем повторное начисление перед проведением остатков.
SAVEPOINT recount;
UPDATE retail.recounts
SET quantity = quantity + 100
WHERE line_id BETWEEN 40501 AND 40600;
ROLLBACK TO SAVEPOINT recount;
RELEASE SAVEPOINT recount;

INSERT INTO retail.inventory AS inventory (sku, warehouse_id, quantity)
SELECT i.sku, i.warehouse_id, i.quantity
FROM retail.recounts AS i
JOIN retail.categories AS c ON c.group_id = i.group_id
WHERE i.line_id BETWEEN 40501 AND 40600 AND c.status = 'active'
ORDER BY i.line_id
ON CONFLICT (sku, warehouse_id) DO UPDATE SET quantity = EXCLUDED.quantity
RETURNING inventory.sku, inventory.warehouse_id, inventory.quantity;

-- Сверяем контрольный артикул с учётом всех поступлений и двух складов резерва.
WITH stock AS MATERIALIZED (
    SELECT sku, warehouse_id, SUM(quantity) AS units
    FROM retail.incoming
    GROUP BY sku, warehouse_id
)
SELECT source.sku,
       source.units AS received_quantity,
       inventory.quantity AS posted_quantity,
       inventory.quantity - source.units AS adjustment,
       neighbor.units AS neighboring_warehouse_quantity,
       reserve.quantity + backup.quantity AS reserve_quantity
FROM stock AS source
JOIN stock AS neighbor ON neighbor.sku = source.sku
JOIN retail.incoming AS reserve ON reserve.sku = source.sku
JOIN retail.incoming AS backup ON backup.sku = source.sku
JOIN retail.inventory AS inventory ON inventory.sku = source.sku
    AND inventory.warehouse_id = source.warehouse_id
WHERE source.sku = 'item-40507'
  AND source.warehouse_id = 8
  AND neighbor.warehouse_id = 9
  AND reserve.warehouse_id = 10
  AND backup.warehouse_id = 1;

COMMIT;
