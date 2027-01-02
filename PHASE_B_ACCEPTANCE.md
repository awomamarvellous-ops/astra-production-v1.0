# ASTRA Phase B acceptance report (2 January 2027)

**Decision: NOT ACCEPTED.** The code for B1 to B7 exists and passes offline tests. Critical evidence from real data, running time and recovery is missing. Phase A is also still incomplete.

| Deliverable | Status | Gap |
|---|---|---|
| Repository audit and source inventory | Implemented, not verified | Based on the uploaded ZIP, not the running service |
| Historical coverage report | Blocked | Needs a real backfill |
| Collection plan and architecture | Partially implemented | Permanent host not chosen |
| Schema and data contract | Implemented, not verified | Instrument rules and fills have no contract |
| Ingestion and backfill | Implemented, not verified | Never run against Bybit |
| Validation and quality | Implemented, not verified | Thresholds untuned; live data not scored; no second source |
| Monitoring and alerting | Partially implemented | A dead collector cannot alert; Telegram alert untested |
| Point-in-time controls | Partially implemented | Availability assumed for backfills; corrections replace earlier values |
| Versioning and lineage | Implemented, not verified | Real data not used |
| Features and labels | Implemented, not verified | Exit labels not checked against real trades |
| Storage and retention | Partially implemented | No retention limit; real growth unmeasured |
| Backup and recovery evidence | Partially implemented | No second-machine restore; off-machine copy is manual |
| Downstream interfaces | Partially implemented | No instrument rules or fills for Phase C; no later phase uses them yet |
| Automated tests | Complete and verified | Offline stand-ins only |
| Deployment and operations | Partially implemented | Nothing deployed; no server steps |

## Evidence still required, in order
1. Backfill real candles and keep the quality scorecard.
2. Run exit labels on a real backup and check several trades by hand.
3. Run the collector for 7 days and record missing minutes.
4. Restore a real backup on another device.
5. Check the Bybit archive files and their terms of use.
6. Install v1.23.0 only after /backup, a PASSED /backupcheck and approval.
