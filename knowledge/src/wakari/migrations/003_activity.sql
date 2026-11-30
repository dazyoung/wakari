-- Daily usage counters for the explorer and the services (searches, questions, page views…).
CREATE TABLE IF NOT EXISTS activity (
  day   date   NOT NULL,
  kind  text   NOT NULL,
  n     bigint NOT NULL DEFAULT 0,
  PRIMARY KEY (day, kind)
);
