CREATE TABLE collection_controls (
  target TEXT PRIMARY KEY,
  paused INTEGER NOT NULL CHECK (paused IN (0, 1))
);
