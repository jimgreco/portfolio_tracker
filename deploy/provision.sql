-- One-time setup of the portfolio database on shared_db, run by the owner as
-- the cluster admin. Passwords are passed as psql variables, never stored:
--   docker exec -i shared_db psql -U admin -v ON_ERROR_STOP=1 \
--     -v migrator_pw="$MIGRATOR_PW" -v runtime_pw="$RUNTIME_PW" < provision.sql
--
-- portfolio_owner     nonlogin, owns every table and sequence
-- portfolio_migrator  runs migrations: SET ROLE portfolio_owner (MIGRATION_ROLE)
-- portfolio_runtime   the app: DML on the app tables only (granted by 001)
--
-- The backup contract (consolidated-deploy CONTRACTS) expects the owner and
-- migrator without login and the runtime with login. The migrator is given
-- LOGIN only for the length of a migration (see deploy/RUNBOOK.md).

CREATE ROLE portfolio_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE portfolio_migrator NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
  PASSWORD :'migrator_pw';
CREATE ROLE portfolio_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
  PASSWORD :'runtime_pw';
GRANT portfolio_owner TO portfolio_migrator WITH INHERIT FALSE, SET TRUE;

CREATE DATABASE portfolio OWNER portfolio_owner;
REVOKE ALL ON DATABASE portfolio FROM PUBLIC;
GRANT CONNECT ON DATABASE portfolio TO portfolio_migrator, portfolio_runtime;

\connect portfolio
ALTER SCHEMA public OWNER TO portfolio_owner;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO portfolio_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE portfolio_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
