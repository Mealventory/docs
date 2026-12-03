# Database and item-photo backup and recovery runbook (#36)

## Scope and recovery objectives

This runbook covers Mealventory's household PostgreSQL records, Alembic revision,
private pantry item photos, storage metadata/policies, and the separate Supabase
Auth identity dependency. **A database dump alone is not a complete Mealventory
backup:** the bytes behind Supabase Storage objects must be protected separately.

The project has **not** verified that a paid Supabase backup or point-in-time
recovery feature is enabled. Confirm the current project plan and backup
capabilities directly with the account owner before promising a recovery point.

| Item | Initial planning target, not a validated SLA |
| --- | --- |
| Recovery time objective (RTO) | 4 hours to restore service in a replacement environment |
| Recovery point objective (RPO) | 24 hours maximum age of the latest consistent, usable DB + photo backups |
| Proposed retention | Seven daily and four weekly encrypted recovery sets |
| Drill cadence | Monthly disposable rehearsal, plus after material schema/storage changes |
| Database owner | Backend / database lead |
| Photo and Auth owner | Supabase project administrator with backend lead |
| Recovery authorization | Project owner confirms restore destination and incident response |

These are **proposals** until owners approve, implement, and observe sufficient
backup coverage. Do not equate the elapsed time of a small synthetic drill with
a production RTO, or the age of a test snapshot with a production RPO.

## What one recovery set must contain

1. **Database:** a recoverable PostgreSQL archive covering Mealventory
   application schemas, data, constraints, indexes and RLS policy definitions.
   Retain a matching `alembic_version` reading and backend commit SHA. The
   backend's Alembic migrations are explicit; a FastAPI restart does not apply them.
2. **Photo bytes:** all objects in the private Supabase Storage bucket
   `pantry-item-images`, including each object's exact path and checksum.
   Inventory `image_ref` values commonly carry household-prefixed object paths.
   Some older refs may be external HTTPS URLs; those *cannot* be reconstructed
   from a bucket export and must be documented as external dependencies.
3. **Storage configuration:** bucket privacy, size/MIME rules, and the storage
   RLS policies from backend migration `20261003_0006`. Include a manifest
   mapping `household_id`, `inventory_items.id`, `image_ref`, bucket/object
   key, byte length, hash and backup timestamp. Database metadata is **not**
   itself a backup of the file content.
4. **Authentication dependency:** the Supabase Auth user IDs required by
   `households.created_by` and `household_members.user_id`, the provider
   configuration, and a documented, supported Auth recovery approach.
   Restoring `public` data without corresponding Auth identities does not
   restore sign-in or membership. Never copy passwords or access tokens into a
   Git repository or test fixture.
5. **Manifest and provenance:** UTC timestamps, backup operator, schema revision,
   object counts and hashes, encryption/retention location, and a successful
   restore check. Keep this manifest separate from secrets.

For an active Supabase-hosted environment, use the provider-supported backup,
export and recovery methods available on that project's plan. Do not run custom
SQL updates on managed `auth` or `storage` tables, and do not claim that
`pg_dump` captures actual Storage file bytes.

## Backup ownership, secrecy and retention

- Keep archives, manifests with private data, and photo objects in encrypted
  access-controlled storage, **outside** frontend bundles, repositories,
  CI artifacts and shared demo folders. The required principle is least
  privilege, with a separate recoverable copy outside the production project.
- Use a server-side, short-lived privileged token only when an approved
  export/restore operation requires it; inject it from a secret manager. Never
  commit `.env`, `PGPASSWORD`, service-role keys, JWT secrets, user data or
  unsigned photo-download links. Disable verbose command tracing.
- Rotate and revoke temporary credentials after the job. Limit who can decrypt
  or delete backups. Document the person responsible for expiration and
  periodically verify that retention and backup schedules actually run.
- A backup failure is a data-protection incident: record the time, notify the
  owners, and do not silently count an incomplete database/photo pair as a
  successful daily backup.
- Take an extra consistent recovery set before destructive migrations or
  account deletion. Record the database snapshot cut-off and the corresponding
  photo-object cut-off; changes between those cut-offs may produce dangling refs.

## Safe disposable recovery rehearsal (no Supabase access)

From the **docs repository** on a machine with Docker and Python 3.11+:

```bash
python scripts/check_docs.py
python scripts/rehearse_backup_restore.py
```

This creates two uniquely named **PostgreSQL 16 containers with no network, no
published ports and no mounted project volumes**. All identities and photos
are synthetic. It does not read `DATABASE_URL`, `ALEMBIC_DATABASE_URL`,
Supabase settings or production credentials.

The actual rehearsal:

1. Creates a source PostgreSQL schema resembling the household, membership,
   pantry and `image_ref` relationships, with two independent households.
2. Creates two valid tiny PNG objects in the private bucket's path convention.
3. Takes a `pg_dump -Fc` archive and a separate photo tar archive with SHA-256
   hashes. Inserts one additional item **after** the backup to simulate a
   possible lost write.
4. Restores into a **different, empty PostgreSQL container** using
   `pg_restore`; separately restores and hashes the exact referenced photo
   bytes.
5. Checks two households, two memberships, three restored items, two matching
   photo objects, and an absent post-backup insert. Queries as a nonprivileged
   synthetic role confirm member A sees two rows and zero from B, and member B
   sees one row and zero from A.
6. Reports measured `restore_elapsed_seconds` (restore through final
   verification) and `snapshot_age_at_verification_seconds` (illustrative
   data-loss window), plus the RLS and hash results in JSON.
7. Force-removes only its **own two containers**, even after a failed check;
   temporary dump and photo data are deleted when the process exits.

The source and target use a deliberately isolated **test-only** PostgreSQL
trust-auth configuration. It must never be used with network access or a
production database. In this drill, `recovery_reader` is a synthetic database
role created separately on both clusters, since PostgreSQL dump archives do
not restore global roles.

GitHub runs this automatically for docs pull requests and on `main` via
[Backup restore rehearsal workflow](../.github/workflows/recovery-drill.yml).
The job needs no production credentials and therefore cannot contact the
production Supabase project.

### How to interpret the drill

The JSON output is the record of the actual synthetic restore. Save its GitHub
Actions run link, UTC date, results, elapsed seconds and simulated data-loss
window in the drill log below. A snapshot with a later source write **must not**
recover that write; a zero-loss claim would be inaccurate.

This is **not** a full live Supabase recovery test. It does not rebuild the
entire Alembic schema, exercise hosted Auth providers, invoke the Supabase
Storage API, restore signed URL validity, or exercise Supabase's actual
`auth.uid()`-based RLS policies. The fixture revision
`synthetic_fixture_1` is intentionally **not** a real Alembic revision.

## Full disaster recovery to an authorized replacement environment

Only an owner-approved operator should perform these steps, using a freshly
created **staging/replacement project**, never the shared active database.

1. **Declare incident and identify cut-off:** capture incident time, last
   verified database backup timestamp, photo export timestamp and any provider
   snapshot/PITR availability. Freeze application writes or deliberately route
   them to read-only maintenance. Communicate the possible loss window.
2. **Verify destination:** write down the *new* Supabase project reference and
   database host, compare them against the live project reference, and obtain
   independent confirmation before any restore command. Do not reuse a shared
   environment file or point Alembic at `DATABASE_URL` by convenience.
3. **Restore schema and data:** use the provider-supported PostgreSQL recovery
   path and compatible PostgreSQL version. Verify the expected tables, foreign
   keys, row counts, integrity, triggers, role/grant and RLS settings.
   Read `SELECT version_num FROM public.alembic_version;` and compare against
   the checked-in backend migrations. Never blindly run the baseline on
   populated tables or `alembic stamp` an unverified schema. Review and apply
   later migrations only after validating the restored revision.
4. **Restore identities safely:** work through the supported Supabase Auth
   recovery process for the replacement project. Check that expected user IDs,
   auth providers and membership records agree. Reissue client configuration
   and sessions as appropriate; never copy JWT secrets or refresh tokens
   casually. A DB-only recovery does not prove Auth restored.
5. **Restore private photo objects:** recreate/verify the
   `pantry-item-images` bucket and its privacy/MIME limits. Upload the archived
   objects to their **exact household-prefixed paths** using a vetted Supabase
   Storage API procedure (server-side credential only). Compare each object's
   byte length and SHA-256 hash to the manifest; explicitly flag missing and
   externally hosted photo URLs. Reapply and verify the storage RLS policies.
   Do not assume a copy of `storage.objects` metadata includes image bytes.
6. **Verify isolation and user journeys:** using separate real staging test
   accounts, verify cross-household reads/writes are forbidden; then sign in,
   load inventory, open multiple restored images, edit one *test* item, refresh,
   and confirm private images do not load without membership. Check related
   recipes, activity, shopping, notification state and signed URL recreation.
7. **Reconcile and cut over:** compare counts by table and household, expected
   snapshot time, orphan/missing object refs, storage hashes and migration
   revision. Record any unrecoverable post-snapshot writes. Have the owner
   approve cutover only after checks succeed, then update secrets and URLs using
   the documented deployment process and monitor for failures.
8. **Cleanup:** revoke temporary admin tokens, securely delete local archives,
   remove staging-only test users and images (never live records), log the
   destination deletion decision and retain a redacted incident report.
   If validation fails, keep production untouched and escalate; **do not**
   apply a partially restored state to the live project.

## Acceptance checks and failure troubleshooting

| Check | Pass criterion | If it fails |
| --- | --- | --- |
| DB restore | Expected revision, schema, tenant counts and constraints | Stop; inspect dump compatibility, role provisioning and Alembic revision |
| Image restore | Every in-bucket `image_ref` matches an object and SHA-256 | Re-export/reupload missing bytes; do not assume metadata equals content |
| Isolation | Account A cannot list/access B's private rows/photos | Block cutover; review membership/RLS/policies and test as non-admin |
| Auth | Restored user IDs resolve and actual sign-in works | Block cutover; repair supported Auth restore and re-test sessions |
| Recovery window | Timestamp of last recoverable DB + photo set is recorded | Treat RPO as unknown until a coordinated set is verified |
| Credentials | No real secrets in logs, workflow or committed files | Revoke leaked keys, purge exposed artifacts and follow security incident playbook |
| Cleanup | Both disposable containers and temp archives removed | Remove only containers tagged for this rehearsal, not shared services |

A passing **synthetic** drill proves only the safety of the fixture, command
path, restored references and simulated isolation. Hosted plan-specific
backups, real data volumes and actual production RTO/RPO require a separately
authorized staging rehearsal.

## Drill log

- **2026-12-03 15:37 UTC**: [GitHub Actions rehearsal #47140809471](https://github.com/Mealventory/docs/actions/runs/47140809471)
  **passed** on two isolated PostgreSQL 16 containers. Verified **2 households**,
  **2 memberships**, **3 restored inventory rows**, and **2 matching PNG objects**
  (SHA-256). A's reader saw **2** items, B's reader saw **1**, and cross-household
  reads returned **0**. The write made *after* the snapshot was correctly absent.
  Measured restore plus verification: **0.999 seconds**; measured snapshot age at
  verification: **1.149 seconds**. These figures are only for the tiny synthetic
  fixture and are neither a production RTO nor a guaranteed backup RPO. The run
  used no live database, Supabase Storage access or production secrets.
- **Remaining production validation**: an authorized operator must rehearse
  the *real* Supabase database, Auth and private Storage export into a new
  staging project. This remains separate from the automated synthetic drill.
