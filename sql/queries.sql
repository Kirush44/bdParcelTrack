-- Q1
SELECT
    id,
    warehouse_id,
    event_type,
    event_time
FROM tracking_events
WHERE parcel_id = :parcel_id
ORDER BY id ASC;

-- Q2
SELECT
    id,
    customer_id,
    status,
    weight_g
FROM parcels
WHERE status = 'delivered';

-- Q3
SELECT
    id,
    warehouse_id,
    event_type,
    event_time
FROM tracking_events
WHERE parcel_id = :parcel_id
ORDER BY event_time DESC, id DESC
LIMIT 10;

-- Q4
SELECT
    w.id,
    w.name,
    COUNT(te.id) AS events_count,
    COUNT(DISTINCT te.parcel_id) AS unique_parcels_count
FROM warehouses AS w
JOIN tracking_events AS te
    ON te.warehouse_id = w.id
GROUP BY w.id, w.name
ORDER BY w.id ASC;