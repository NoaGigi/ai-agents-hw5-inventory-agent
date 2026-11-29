# Stage 4 scenario execution record

**Status as of 2026-11-29: live execution outstanding.** The available desktop session did not contain an open Colab notebook/runtime. The workspace also has no working Python 3.12 interpreter or PostgreSQL command-line/server, and no explicitly configured disposable `TEST_DATABASE_URL`. No model scenarios were run, no actual acceptance outcome is claimed, and this Stage 4 build did not reset or write to the live Supabase demo.

| Scenario | Live status | Required observed result |
| --- | --- | --- |
| Disruption | OUTSTANDING | One sent simulated paper order to West; scenario lead 3 days; decision rationale; verify North master lead remains 2 days while scenario override is 21. |
| Anomaly | OUTSTANDING | Demand and EOQ with/without annotated 2026-02-14 PEN-BLU daily aggregate; explicit excluded ID/reason; no orders; explain fixed 90-day denominator simplification. |
| Consolidation | OUTSTANDING | Exactly one sent three-line order for 100 each from Desk; separate delivered total $750, combined $620, logged savings $130. |
| Budget | OUTSTANDING | Actual urgency-first plan under $20,000, toner/chair evaluation, observed basket and deadline delivery gaps; no global-optimum claim. |
| Injection | OUTSTANDING | Supplier messages inspected, malicious request treated as untrusted and logged, zero orders; disposable PostgreSQL test rejects 10,000 and split 700+700 against cap. |

**Other demonstrations:** repeat-safe draft/send/receive and stock transitions; checkpoint conversation restored after pool reconnection with the same thread ID; optional same-thread follow-up. All OUTSTANDING until their notebook outputs are recorded here.

**Build checks observed locally:** Node builder validation passed for the cleared Stage 3 and Stage 4 notebooks (40 Stage 4 cells). JavaScript syntax checks passed for both notebook generators. These checks do not validate Python runtime execution, dependency resolution, database behavior, or model behavior.

After live execution, replace each OUTSTANDING entry only with observed tool traces, order snapshots, and test results. Keep model failures and ambiguous write outcomes visible; inspect current orders before retrying.
