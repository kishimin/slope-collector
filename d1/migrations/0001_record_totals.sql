CREATE TABLE record_totals (
  entity_id INTEGER PRIMARY KEY,
  total INTEGER NOT NULL CHECK (total >= 0)
);

INSERT INTO record_totals (entity_id, total)
SELECT entity_id, count(*) FROM records GROUP BY entity_id;

-- Entity IDs are positive. Zero is reserved for the total across all members.
INSERT INTO record_totals (entity_id, total)
SELECT 0, coalesce(sum(total), 0) FROM record_totals;

CREATE TRIGGER record_totals_after_insert
AFTER INSERT ON records
BEGIN
  INSERT INTO record_totals (entity_id, total)
  VALUES (0, 1), (NEW.entity_id, 1)
  ON CONFLICT (entity_id) DO UPDATE SET total = total + 1;
END;

CREATE TRIGGER record_totals_after_delete
AFTER DELETE ON records
BEGIN
  UPDATE record_totals SET total = total - 1
  WHERE entity_id IN (0, OLD.entity_id);
END;

CREATE TRIGGER record_totals_after_move
AFTER UPDATE OF entity_id ON records
WHEN OLD.entity_id <> NEW.entity_id
BEGIN
  UPDATE record_totals SET total = total - 1 WHERE entity_id = OLD.entity_id;
  INSERT INTO record_totals (entity_id, total)
  VALUES (NEW.entity_id, 1)
  ON CONFLICT (entity_id) DO UPDATE SET total = total + 1;
END;
