-- Additive migration; execute explicitly as product owner, never on API startup.
CREATE TABLE IF NOT EXISTS smart_money.eval_freeze(
 singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
 enabled boolean NOT NULL DEFAULT false,
 batch_id uuid REFERENCES smart_money.data_batches,
 updated_at timestamptz NOT NULL DEFAULT now(),
 CHECK(NOT enabled OR batch_id IS NOT NULL)
);
INSERT INTO smart_money.eval_freeze(singleton) VALUES(true) ON CONFLICT DO NOTHING;
ALTER TABLE smart_money.eval_results ADD COLUMN IF NOT EXISTS evaluation jsonb NOT NULL DEFAULT '{}';
ALTER TABLE smart_money.eval_summaries ADD COLUMN IF NOT EXISTS metrics jsonb NOT NULL DEFAULT '{}';
DO $$ BEGIN
 IF EXISTS(SELECT FROM pg_roles WHERE rolname='sm_eval') THEN
  GRANT SELECT,INSERT,UPDATE ON smart_money.eval_freeze TO sm_eval;
 END IF;
 IF EXISTS(SELECT FROM pg_roles WHERE rolname='sm_etl') THEN
  GRANT SELECT ON smart_money.eval_freeze TO sm_etl;
 END IF;
END $$;

-- Also blocks an old ETL process that has not loaded the new Python freeze check.
CREATE OR REPLACE FUNCTION smart_money.guard_eval_freeze() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 PERFORM pg_advisory_xact_lock(hashtextextended('smart_money:etl_publish',0));
 IF EXISTS(SELECT FROM smart_money.eval_freeze WHERE singleton AND enabled) THEN
  RAISE EXCEPTION 'evaluation source is frozen; unfreeze before publishing';
 END IF;
 IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
 RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS evaluation_freeze_guard ON smart_money.active_snapshot;
CREATE TRIGGER evaluation_freeze_guard BEFORE INSERT OR UPDATE OR DELETE ON smart_money.active_snapshot
 FOR EACH ROW EXECUTE FUNCTION smart_money.guard_eval_freeze();
