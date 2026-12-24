-- OPTIONAL administrator migration after all legacy LangGraph workers are stopped.
-- The new application does not read this schema. Preserve all historical checkpoint data.
-- This script never drops schemas, tables, logins or shared roles.
DO $$ BEGIN
 IF EXISTS (SELECT FROM pg_namespace WHERE nspname='agent_checkpoint') THEN
  REVOKE ALL ON SCHEMA agent_checkpoint FROM PUBLIC;
  IF EXISTS (SELECT FROM pg_roles WHERE rolname='sm_checkpoint') THEN
   REVOKE ALL ON SCHEMA agent_checkpoint FROM sm_checkpoint;
   REVOKE ALL ON ALL TABLES IN SCHEMA agent_checkpoint FROM sm_checkpoint;
   REVOKE ALL ON ALL SEQUENCES IN SCHEMA agent_checkpoint FROM sm_checkpoint;
  END IF;
 END IF;
 IF EXISTS (SELECT FROM pg_roles WHERE rolname='sm_checkpoint') AND
    EXISTS (SELECT FROM pg_roles WHERE rolname='sm_mock_checkpoint') THEN
  REVOKE sm_checkpoint FROM sm_mock_checkpoint;
 END IF;
END $$;
