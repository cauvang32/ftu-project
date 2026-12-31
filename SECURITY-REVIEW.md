# PostgreSQL Server Security and Performance Review

**Review date:** 2026-12-31
**Scope:** `server-postgres/` application, database schema/queries, deployment configuration, and secrets generation.

## Summary

The review identified one high-severity authentication issue and two performance risks that become more significant as usage and stored data grow. This report records findings only; no runtime changes were made.

## Security findings

| # | Severity | File | Lines | Vulnerability | Confidence |
|---|----------|------|-------|---------------|------------|
| 1 | 🟠 HIGH | `server-postgres/scripts/init_secrets.sh` | 124 | Production secrets generation configures the same student demo password for every student. The login route accepts it for any matching student identifier and creates a student session; a reachable production login can therefore permit student impersonation. | 9/10 |

### 1. Shared student credential is enabled by the production generator

`init_secrets.sh` sets `AUTH_REQUIRED=true` in production but also writes a shared student demo password. The login handler checks that shared value and then looks up a student by student code or email before issuing a session (`server-postgres/app/ftu_qc/routers/auth.py:66-89`). The production startup guards validate database, Redis, and staff credentials, but do not reject this student demo credential (`server-postgres/app/ftu_qc/app_factory.py:30-35`).

**Impact:** Anyone who can reach the login endpoint and knows or guesses a student identifier can impersonate that student and access student-scoped records and actions.

**Recommendation:** Disable shared demo-password authentication in production and use individually verified credentials or institutional SSO. Fail production startup when demo student authentication is enabled.

## Performance findings

| # | Severity | File | Lines | Finding | Confidence |
|---|----------|------|-------|---------|------------|
| 1 | 🟡 MEDIUM | `server-postgres/app/ftu_qc/routers/appeals.py` | 154-165 | The audit endpoint reads, materializes, and returns the entire audit log without pagination or a row limit. Response time, database work, and application memory grow with the audit history. | 9/10 |
| 2 | 🟡 MEDIUM | `server-postgres/app/ftu_qc/db.py` | 16-17 | Each database operation creates a new PostgreSQL connection; there is no connection pool. Under concurrent or replicated workloads, repeated connection setup adds latency and increases connection churn against PostgreSQL. | 8/10 |

**Recommendations:** Add bounded, stable pagination (and appropriate filters) to audit-history retrieval. Use a bounded PostgreSQL connection pool sized to the application's concurrency and database limits.

## Review rounds and limitations

The initial pass covered the PostgreSQL application, SQL schema and query catalog, and deployment/secrets configuration. A second pass traced the shared student credential from generation through login and checked the unbounded response and connection lifecycle. Findings are based on static inspection; no production database, deployment, or representative load profile was available, so performance impact has not been benchmarked.
