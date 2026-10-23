# API lifecycle and breaking-change policy (Appendix A #44)

Status: **adopted for this repo**; consumers beyond the bundled UI do not exist yet.

## Contract

`docs/openapi.json` is generated from the code (`python -m homereach.api.export_openapi ../docs/openapi.json`) and committed.
CI fails if it is stale. The frontend types (`frontend/src/api/schema.d.ts`) are generated from it, and CI fails if they drift.
A frontend test also checks that every path the UI calls exists in the contract.

## Versioning

- Public paths are under `/api/v1`. Machine-only paths are under `/internal/v1` and need a signed job claim.
- Routes that are pilot-only carry `x-pilot-only: true`.
- Error responses always use `{error:{code,message,details,requestId}}`; codes are listed at `GET /api/v1/meta/problem-codes` and
  are stable identifiers.

## What counts as breaking

Removing or renaming a path, field, enum value or error code; making an optional field required; narrowing accepted values;
changing the meaning of a field; tightening authorization in a way existing clients cannot satisfy. Adding optional fields,
paths, enum values that clients must already tolerate, or new error codes is **not** breaking.

## Lists and paging

A list that can grow with the data is paged with a keyset cursor: `?cursor=<next_cursor>&limit=<n>`, a stable order ending in a
unique id, and `next_cursor: null` on the last page. The workspace defaults to 50 (ceiling 200) and the referral list to 25 (ceiling 100); legal holds, identity
reviews and a patient's disclosures default to 100 (ceiling 500). An unknown or out-of-scope cursor is `422`. A client that needs
the whole list must follow `next_cursor` until it is null; a list that was once complete in one reply and is now paged is announced
in the changelog.

Two reads are complete on purpose and are not paged: the downtime schedule export (a printout is only safe if it is whole) and a
clinician's own offline schedule (a bounded window for one person). If either grows enough to matter, that is a product decision,
not a quiet cap.

## Process

1. Additive change: update code, regenerate both artifacts in the same PR.
2. Breaking change: add a new version path (`/api/v2/...`), keep v1 working, mark v1 deprecated in the contract, announce the
   date, and remove only after the owner records that no client uses it.
3. A change that affects authorization or protected-data exposure also updates the authorization matrix tests and the ADR.

## Breaking-change check

On every pull request, CI compares `docs/openapi.json` with the base branch's copy using `homereach.api.openapi_compat` and
fails on: a removed path, method or response status; a new required parameter; a removed or retyped property; a removed enum
value; a newly required request property. Additions pass. It is a conservative structural check, not a proof of compatibility:
semantic changes (a field changing meaning) still need review. A deliberate break goes on a new versioned path instead.
