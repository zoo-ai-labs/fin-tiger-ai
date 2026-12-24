-- OPTIONAL administrator setup for separate ETL/reader/session/evaluation logins.
-- The shared-development sm_app account owns its product objects and
-- does not need these cluster-level roles. bootstrap enables this only explicitly.
-- Never revoke/grant privileges on shared public or another product's schema.
DO $$ DECLARE n text; BEGIN
 FOREACH n IN ARRAY ARRAY['sm_reader','sm_etl','sm_session','sm_eval'] LOOP
  IF NOT EXISTS(SELECT FROM pg_roles WHERE rolname=n) THEN
   EXECUTE format('CREATE ROLE %I NOLOGIN',n);
  END IF;
 END LOOP;
END $$;
REVOKE ALL ON SCHEMA smart_money FROM PUBLIC;
GRANT USAGE ON SCHEMA smart_money TO sm_reader,sm_etl,sm_session,sm_eval;
GRANT SELECT ON smart_money.data_batches,smart_money.active_snapshot,
 smart_money.wallet_metrics,smart_money.wallet_vectors TO sm_reader,sm_etl,sm_eval;
GRANT INSERT,UPDATE ON smart_money.data_batches,smart_money.active_snapshot,
 smart_money.wallet_metrics,smart_money.wallet_vectors TO sm_etl;
GRANT SELECT,INSERT,UPDATE ON smart_money.chat_sessions,smart_money.conversation_logs TO sm_session;
GRANT INSERT ON smart_money.application_logs TO sm_session,sm_etl,sm_eval;
GRANT SELECT(event_id) ON smart_money.application_logs TO sm_session,sm_etl,sm_eval;
GRANT USAGE,SELECT ON SEQUENCE smart_money.application_logs_log_id_seq TO sm_session,sm_etl,sm_eval;
-- Explicitly enumerate evaluation tables: ALL TABLES would also expose conversations.
GRANT SELECT,INSERT,UPDATE ON smart_money.eval_dataset,smart_money.eval_runs,
 smart_money.eval_results,smart_money.eval_summaries TO sm_eval;
GRANT SELECT ON smart_money.wallet_evidence TO sm_reader,sm_eval;
GRANT SELECT,INSERT,UPDATE ON smart_money.smart_money_rate_limits TO sm_session;

GRANT SELECT,INSERT,UPDATE ON smart_money.eval_freeze TO sm_eval;
GRANT SELECT ON smart_money.eval_freeze TO sm_etl;
