CREATE INDEX idx_tracking_events_parcel_time_id
    ON tracking_events (parcel_id, event_time DESC, id DESC);

CREATE INDEX idx_tracking_events_wh_parcel
    ON tracking_events (warehouse_id, parcel_id);