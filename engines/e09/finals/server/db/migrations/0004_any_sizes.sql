-- Any size names (S, 2XL, 41, "Free size"), any number of sizes: the two tables that listed S, M, L, XL in a CHECK are rebuilt without it, rows and keys unchanged.
-- Nothing refers to these two tables, so they can be dropped and renamed inside the transaction of the step.
CREATE TABLE order_quantities_new (
  order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
  size     TEXT NOT NULL CHECK (length(size) BETWEEN 1 AND 24),
  quantity INTEGER NOT NULL CHECK (quantity >= 0),
  PRIMARY KEY (order_id, size)
) WITHOUT ROWID;
INSERT INTO order_quantities_new (order_id, size, quantity) SELECT order_id, size, quantity FROM order_quantities;
DROP TABLE order_quantities;
ALTER TABLE order_quantities_new RENAME TO order_quantities;

CREATE TABLE marker_sets_new (
  marker_id INTEGER NOT NULL REFERENCES markers(id) ON DELETE CASCADE,
  size      TEXT NOT NULL CHECK (length(size) BETWEEN 1 AND 24),
  sets      INTEGER NOT NULL CHECK (sets >= 0),
  PRIMARY KEY (marker_id, size)
) WITHOUT ROWID;
INSERT INTO marker_sets_new (marker_id, size, sets) SELECT marker_id, size, sets FROM marker_sets;
DROP TABLE marker_sets;
ALTER TABLE marker_sets_new RENAME TO marker_sets;
