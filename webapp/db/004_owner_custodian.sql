-- Who owns an account and who holds it: free text, shown before the account's
-- name ("<owner> <custodian> <name>") and used to order the accounts list.
ALTER TABLE accounts ADD COLUMN owner     TEXT NOT NULL DEFAULT '';
ALTER TABLE accounts ADD COLUMN custodian TEXT NOT NULL DEFAULT '';
