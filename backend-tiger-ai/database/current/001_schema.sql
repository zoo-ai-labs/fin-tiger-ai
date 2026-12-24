-- Storage ownership: every table below is stored in PostgreSQL; pgvector is an in-database extension.
-- Only smart_money.wallet_vectors.behavior_vector uses vector(16): offline wallet BEHAVIOR features,
-- not 1536-dimensional text embeddings from ai-auto-audit. All other columns/tables use ordinary types.
-- All 14 product tables (7 business, 5 evaluation, 2 operational) live in smart_money.
-- smart_money.wallet_evidence is a view, not another stored table or a vector collection.
-- Current retrieval is exact cosine + SQL BM25/RRF; no HNSW/IVFFlat index is created here.
-- Shared contract_audit deployment: reuse the existing pgvector extension without relocating it.
-- bootstrap.py checks the extension before executing this file. No public privileges are changed.
-- Initialize this product namespace only; existing business/evaluation/public objects stay in place.
-- Do not run the historical database/001_schema.sql or automatically move old data.
DO $$ BEGIN
 IF NOT EXISTS(SELECT FROM pg_namespace WHERE nspname='smart_money') THEN
  CREATE SCHEMA smart_money;
 END IF;
END $$;
-- Ordinary PostgreSQL: product-local version marker, never the shared public schema.
CREATE TABLE IF NOT EXISTS smart_money.smart_money_schema_version(version integer PRIMARY KEY);
INSERT INTO smart_money.smart_money_schema_version VALUES (1) ON CONFLICT DO NOTHING;
CREATE DOMAIN smart_money.solana_address AS varchar(44)
 CHECK (VALUE ~ '^[1-9A-HJ-NP-Za-km-z]{32,44}$');
CREATE DOMAIN smart_money.finite_amount AS numeric(38,12)
 CHECK (VALUE NOT IN ('NaN'::numeric,'Infinity'::numeric,'-Infinity'::numeric));
CREATE DOMAIN smart_money.unit_ratio AS numeric(12,9) CHECK(VALUE BETWEEN 0 AND 1);
-- Ordinary PostgreSQL: batch/version metadata and quality_report.scaler normalization artifacts.
CREATE TABLE smart_money.data_batches(
 batch_id uuid PRIMARY KEY,
 source text NOT NULL CHECK(source IN ('mock_dune','dune')),
 chain text NOT NULL DEFAULT 'solana' CHECK(chain='solana'),
 as_of timestamptz NOT NULL,
 source_watermark timestamptz NOT NULL CHECK(source_watermark>=as_of),
 source_executions jsonb NOT NULL,
 metric_version text NOT NULL,
 feature_version text NOT NULL,
 source_hash text NOT NULL,
 status text NOT NULL CHECK(status IN ('loading','validated','published','failed')),
 quality_report jsonb NOT NULL DEFAULT '{}',
 revoked boolean NOT NULL DEFAULT false,
 created_at timestamptz NOT NULL DEFAULT now(),
 published_at timestamptz,
 UNIQUE(source,as_of,source_hash),
 CHECK(as_of=date_trunc('day',as_of AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'),
 CHECK((status='published')=(published_at IS NOT NULL))
);
-- Ordinary PostgreSQL: atomic published-batch pointer.
CREATE TABLE smart_money.active_snapshot(
 singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
 batch_id uuid NOT NULL REFERENCES smart_money.data_batches,
 updated_at timestamptz NOT NULL DEFAULT now()
);
-- Ordinary PostgreSQL: financial facts, labels and raw features.vector_inputs JSONB; not vector storage.
CREATE TABLE smart_money.wallet_metrics(
 batch_id uuid NOT NULL REFERENCES smart_money.data_batches,
 wallet_address smart_money.solana_address NOT NULL,
 window_days smallint NOT NULL CHECK(window_days IN (30,180)),
 realized_pnl_sol smart_money.finite_amount NOT NULL,
 invested_capital_sol smart_money.finite_amount NOT NULL CHECK(invested_capital_sol>=0),
 roi numeric GENERATED ALWAYS AS(realized_pnl_sol/NULLIF(invested_capital_sol,0)) STORED,
 winning_closes integer NOT NULL CHECK(winning_closes>=0),
 losing_closes integer NOT NULL CHECK(losing_closes>=0),
 breakeven_closes integer NOT NULL CHECK(breakeven_closes>=0),
 closed_trades integer GENERATED ALWAYS AS(winning_closes+losing_closes) STORED,
 win_rate numeric GENERATED ALWAYS AS(winning_closes::numeric/NULLIF(winning_closes+losing_closes,0)) STORED,
 trade_count integer NOT NULL CHECK(trade_count>=0),
 token_count integer NOT NULL CHECK(token_count BETWEEN 0 AND trade_count),
 active_days integer NOT NULL CHECK(active_days BETWEEN 0 AND window_days),
 labels jsonb NOT NULL DEFAULT '{}',
 short_term_confidence smart_money.unit_ratio GENERATED ALWAYS AS((labels#>>'{short_term,confidence}')::numeric) STORED,
 steady_confidence smart_money.unit_ratio GENERATED ALWAYS AS((labels#>>'{steady,confidence}')::numeric) STORED,
 is_blocked boolean GENERATED ALWAYS AS(labels ? 'blocked') STORED,
 features jsonb NOT NULL DEFAULT '{}',
 data_coverage smart_money.unit_ratio NOT NULL,
 eligible boolean NOT NULL DEFAULT false,
 exclusion_reasons text[] NOT NULL DEFAULT '{}',
 computed_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(batch_id,wallet_address,window_days),
 CHECK(winning_closes+losing_closes+breakeven_closes<=trade_count),
 CHECK(NOT eligible OR NOT (labels ? 'blocked')),
 CHECK(jsonb_typeof(features)='object' AND jsonb_typeof(labels)='object')
);
CREATE INDEX metrics_rank ON smart_money.wallet_metrics(batch_id,window_days,realized_pnl_sol DESC,wallet_address) WHERE eligible;
-- Q9 boundary retrieval: ordered probes and deterministic equal-value ties.
CREATE INDEX IF NOT EXISTS metrics_neighbor_pnl
 ON smart_money.wallet_metrics(batch_id,window_days,realized_pnl_sol,wallet_address)
 WHERE eligible AND NOT is_blocked AND realized_pnl_sol IS NOT NULL;
CREATE INDEX IF NOT EXISTS metrics_neighbor_roi
 ON smart_money.wallet_metrics(batch_id,window_days,roi,wallet_address)
 WHERE eligible AND NOT is_blocked AND roi IS NOT NULL;
CREATE INDEX IF NOT EXISTS metrics_neighbor_win_rate
 ON smart_money.wallet_metrics(batch_id,window_days,win_rate,wallet_address)
 WHERE eligible AND NOT is_blocked AND win_rate IS NOT NULL;
CREATE INDEX IF NOT EXISTS metrics_neighbor_trades
 ON smart_money.wallet_metrics(batch_id,window_days,trade_count,wallet_address)
 WHERE eligible AND NOT is_blocked AND trade_count IS NOT NULL;

-- PostgreSQL table with the ONLY pgvector column: behavior_vector vector(16); metadata stays relational.
CREATE TABLE smart_money.wallet_vectors(
 batch_id uuid NOT NULL,
 wallet_address smart_money.solana_address NOT NULL,
 window_days smallint NOT NULL,
 feature_version text NOT NULL,
 behavior_vector vector(16) NOT NULL CHECK(vector_norm(behavior_vector)>0),
 document_terms text[] NOT NULL,
 document_text text NOT NULL,
 trusted boolean NOT NULL DEFAULT false,
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(batch_id,wallet_address,window_days),
 FOREIGN KEY(batch_id,wallet_address,window_days) REFERENCES smart_money.wallet_metrics
);
-- Ordinary PostgreSQL GIN over text[] terms; not HNSW/IVFFlat and not the BM25 scorer.
CREATE INDEX vector_terms ON smart_money.wallet_vectors USING gin(document_terms);
-- Ordinary PostgreSQL: session ownership and expiry.
CREATE TABLE smart_money.chat_sessions(
 session_id uuid PRIMARY KEY,
 principal_id text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 expires_at timestamptz NOT NULL DEFAULT(now()+interval '30 days')
);
-- Ordinary PostgreSQL: request ledger, allowlisted context and final responses; no persisted intermediate vectors.
CREATE TABLE smart_money.conversation_logs(
 request_id uuid PRIMARY KEY,
 session_id uuid NOT NULL REFERENCES smart_money.chat_sessions,
 request_hash text NOT NULL,
 turn_no integer NOT NULL CHECK(turn_no>0),
 -- Raw user input is intentionally not persisted. Only allowlisted structured context is retained.
 input_text text NOT NULL DEFAULT '[redacted]',
 context_summary jsonb NOT NULL DEFAULT '{}',
 intent text,
 batch_id uuid REFERENCES smart_money.data_batches,
 response_payload jsonb,
 status text NOT NULL CHECK(status IN ('running','completed','failed','cancelled')),
 error_code text,
 trace_id text,
 execution_token uuid NOT NULL,
 attempt_count integer NOT NULL DEFAULT 1,
 created_at timestamptz NOT NULL DEFAULT now(),
 completed_at timestamptz,
 UNIQUE(session_id,turn_no),
 CHECK((status='running')=(completed_at IS NULL))
);
CREATE INDEX conversation_recent ON smart_money.conversation_logs(session_id,turn_no DESC) WHERE status='completed';
-- Ordinary PostgreSQL: allowlisted application/audit events.
CREATE TABLE smart_money.application_logs(
 log_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 event_id uuid NOT NULL UNIQUE,
 request_id uuid,
 event_name text NOT NULL,
 details jsonb NOT NULL DEFAULT '{}',
 created_at timestamptz NOT NULL DEFAULT now()
);
-- Four evaluation tables: immutable run manifest and per-case results, independent of chat cleanup.
-- Ordinary PostgreSQL: versioned evaluation cases and ground truth.
CREATE TABLE smart_money.eval_dataset(
 case_version_id uuid PRIMARY KEY,
 dataset_version text NOT NULL,
 case_id text NOT NULL,
 scenario text NOT NULL,
 test_case jsonb NOT NULL,
 ground_truth jsonb NOT NULL,
 UNIQUE(dataset_version,case_id)
);
-- Ordinary PostgreSQL: frozen evaluation manifests and configuration.
CREATE TABLE smart_money.eval_runs(
 run_id uuid PRIMARY KEY,
 run_key text NOT NULL UNIQUE,
 batch_id uuid NOT NULL REFERENCES smart_money.data_batches,
 dataset_manifest jsonb NOT NULL,
 config_snapshot jsonb NOT NULL,
 dataset_hash text NOT NULL,
 config_hash text NOT NULL,
 compare_to_run_id uuid REFERENCES smart_money.eval_runs,
 status text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now()
);
-- Ordinary PostgreSQL: case outputs, assertions and scores; JSONB is not a vector index.
CREATE TABLE smart_money.eval_results(
 result_id uuid PRIMARY KEY,
 run_id uuid NOT NULL REFERENCES smart_money.eval_runs,
 case_version_id uuid NOT NULL REFERENCES smart_money.eval_dataset,
 status text NOT NULL,
 model_output jsonb,
 assertion_results jsonb NOT NULL DEFAULT '[]',
 evaluation jsonb NOT NULL DEFAULT '{}',
 score numeric CHECK(score BETWEEN 0 AND 1),
 UNIQUE(run_id,case_version_id)
);
-- Ordinary PostgreSQL: aggregated evaluation counts and gates.
CREATE TABLE smart_money.eval_summaries(
 summary_id uuid PRIMARY KEY,
 run_id uuid NOT NULL REFERENCES smart_money.eval_runs,
 scope_key text NOT NULL,
 expected_count integer NOT NULL,
 passed_count integer NOT NULL,
 pass_rate numeric GENERATED ALWAYS AS(passed_count::numeric/NULLIF(expected_count,0)) STORED,
 gate_verdict text NOT NULL,
 metrics jsonb NOT NULL DEFAULT '{}',
 UNIQUE(run_id,scope_key)
);
CREATE FUNCTION smart_money.protect_run() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.dataset_manifest IS DISTINCT FROM NEW.dataset_manifest OR
    OLD.config_snapshot IS DISTINCT FROM NEW.config_snapshot OR
    OLD.batch_id IS DISTINCT FROM NEW.batch_id OR
    OLD.dataset_hash IS DISTINCT FROM NEW.dataset_hash OR
    OLD.config_hash IS DISTINCT FROM NEW.config_hash THEN
  RAISE EXCEPTION 'frozen evaluation run cannot be changed';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER frozen_run BEFORE UPDATE ON smart_money.eval_runs FOR EACH ROW EXECUTE FUNCTION smart_money.protect_run();

-- Evidence view contains SQL-only display values and authorized qualitative predicates.
CREATE VIEW smart_money.wallet_evidence WITH (security_invoker=true) AS
SELECT m.*,
 m.wallet_address::text AS wallet_text,
 m.realized_pnl_sol::text AS pnl_sol,
 m.roi::text AS roi_text,
 m.win_rate::text AS win_rate_text,
 m.data_coverage::text AS coverage_text,
 m.window_days::text AS window_text,
 round(m.realized_pnl_sol,2)::text AS pnl_display_text,
 round(m.roi*100,2)::text AS roi_percent_text,
 round(m.win_rate*100,2)::text AS win_rate_percent_text,
 m.trade_count::text AS trade_count_text,
 m.token_count::text AS token_count_text,
 m.closed_trades::text AS closed_trades_text,
 m.batch_id::text||':'||m.wallet_address||':'||m.window_days::text AS evidence_id,
 CASE WHEN m.realized_pnl_sol>0 THEN 'PNL_POSITIVE' WHEN m.realized_pnl_sol<0 THEN 'PNL_NEGATIVE' ELSE 'PNL_BREAKEVEN' END AS pnl_claim_code,
 CASE WHEN m.roi IS NULL THEN 'ROI_UNAVAILABLE' ELSE 'ROI_AVAILABLE' END AS roi_claim_code,
 CASE WHEN m.trade_count>0 THEN 'ACTIVITY_RECORDED' ELSE 'NO_ACTIVITY' END AS activity_claim_code,
 CASE WHEN m.realized_pnl_sol>0 THEN 'positive_with_risks' WHEN m.realized_pnl_sol<0 THEN 'negative' ELSE 'mixed' END AS verdict_code,
 'HISTORY_ONLY'::text AS history_claim_code,
 (SELECT coalesce(jsonb_agg(jsonb_build_object('name',names.name,'value',x.value,'unit',names.unit,
                     'source','database','evidence_id',m.batch_id::text||':'||m.wallet_address||':'||m.window_days::text) ORDER BY x.idx),'[]'::jsonb)
  FROM jsonb_array_elements_text(CASE WHEN jsonb_typeof(m.features->'vector_inputs')='array' THEN m.features->'vector_inputs' ELSE '[]'::jsonb END) WITH ORDINALITY x(value,idx)
  JOIN (VALUES(1,'daily_trade_frequency','events_per_day'),(2,'active_day_ratio','ratio'),
   (3,'median_holding','seconds'),(4,'p90_holding','seconds'),(5,'median_buy','SOL'),(6,'p90_buy','SOL'),
   (7,'token_diversity','tokens'),(8,'top_token_weight','ratio'),(9,'net_win_rate','ratio'),(10,'roi','ratio'),
   (11,'daily_pnl_stddev','SOL'),(12,'drawdown_to_capital','ratio'),(13,'sell_buy_ratio','ratio'),
   (14,'interval_variation','ratio'),(15,'hour_entropy','ratio'),(16,'same_slot_ratio','ratio')) names(idx,name,unit) USING(idx)
 ) AS feature_items
FROM smart_money.wallet_metrics m;
-- Shared operational counters, outside the seven business tables.
-- Ordinary PostgreSQL: operational rate-limit counters; not data shared with ai-auto-audit.
CREATE TABLE smart_money.smart_money_rate_limits(
 kind text NOT NULL,key_hash text NOT NULL,minute timestamptz NOT NULL,
 used integer NOT NULL,PRIMARY KEY(kind,key_hash,minute)
);

-- Published evidence is append-only. Even ETL credentials cannot silently rewrite facts
-- already referenced by a conversation, a checkpoint or a frozen evaluation run.
CREATE FUNCTION smart_money.guard_published_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE selected_batch uuid;
BEGIN
 selected_batch := CASE WHEN TG_OP='DELETE' THEN OLD.batch_id ELSE NEW.batch_id END;
 IF EXISTS(SELECT 1 FROM smart_money.data_batches WHERE batch_id=selected_batch AND status='published') OR
    (TG_OP='UPDATE' AND EXISTS(SELECT 1 FROM smart_money.data_batches WHERE batch_id=OLD.batch_id AND status='published')) THEN
  RAISE EXCEPTION 'published evidence is immutable' USING ERRCODE='23514';
 END IF;
 RETURN CASE WHEN TG_OP='DELETE' THEN OLD ELSE NEW END;
END $$;
CREATE TRIGGER immutable_metrics BEFORE INSERT OR UPDATE OR DELETE ON smart_money.wallet_metrics
 FOR EACH ROW EXECUTE FUNCTION smart_money.guard_published_evidence();
CREATE TRIGGER immutable_vectors BEFORE INSERT OR UPDATE OR DELETE ON smart_money.wallet_vectors
 FOR EACH ROW EXECUTE FUNCTION smart_money.guard_published_evidence();
CREATE FUNCTION smart_money.guard_published_batch() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.status='published' AND
   (to_jsonb(OLD)-'revoked') IS DISTINCT FROM (to_jsonb(NEW)-'revoked') THEN
  RAISE EXCEPTION 'published batch metadata is immutable' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER immutable_batch BEFORE UPDATE ON smart_money.data_batches
 FOR EACH ROW EXECUTE FUNCTION smart_money.guard_published_batch();

-- Durable evaluation freeze; publisher checks under its publication lock.
CREATE TABLE smart_money.eval_freeze(
 singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
 enabled boolean NOT NULL DEFAULT false,
 batch_id uuid REFERENCES smart_money.data_batches,
 updated_at timestamptz NOT NULL DEFAULT now(),
 CHECK(NOT enabled OR batch_id IS NOT NULL)
);
INSERT INTO smart_money.eval_freeze(singleton) VALUES(true);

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
