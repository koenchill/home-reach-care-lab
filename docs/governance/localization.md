# Localization and translation governance (Appendix A #45)

Status: **draft.** Supported locales and the translation owner are a human decision (H0.7, Open). Until then the product ships
**English only**, and that is enforced, not assumed.

## What the code enforces today

- Every user-visible string lives in the catalog `frontend/src/i18n/en.ts`; components use keys.
- `frontend/src/i18n/i18n.test.ts` fails on: a key used in code but missing from the catalog, a catalog key nothing uses, a
  hard-coded sentence in a component, and **any locale file other than `en.ts`** (this keeps unreviewed translations out).
- Safety-relevant messages (degraded-mode staff messages, error envelope messages) are plain, short, and carry a stable `code`
  so a translated message never changes what the program does.

## Rules before adding a locale

1. H0.7 records the locale list, the translation owner and the clinical reviewer, with a date.
2. Clinical and safety wording is translated by a qualified person and **back-reviewed** by a second; machine translation alone
   is not acceptable for patient-facing or safety text.
3. The "only English is shipped" assertion in `i18n.test.ts` is changed to the approved locale list in the same PR as the
   catalog, with the reviewer named in the PR. A test that is loosened without H0.7 recorded must be rejected in review.
4. Dates, times and time zones use the existing timezone utilities (`homereach.domain.timeutil`), never string formatting by locale alone.
5. Right-to-left layouts, longer strings and screen-reader behaviour are checked (axe tests already run on the English UI).
6. Identifiers, codes and audit text stay in English; only presentation is localized.

## Out of scope

Interpreter scheduling and language-based care matching are workflow decisions for the clinical lead, not features here.
