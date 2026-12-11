# V3 pass workflow transaction (DEV, phase 8)

Base: `15a382bc09897832a8d4a7e3ad99e9337b10983d`.

- Confirmed testing pass enters promotion; confirmed promotion pass enters startup. The receipt clock is not initialized by this transition. It still requires actual post-pass WFS receipt evidence.
- The same scoped workflow evidence is reread with a Listing row lock. Existing active clearance, archived/manual states, conflicting revisions, and events after the cycle cutoff do not write. The event fingerprint is stored in existing immutable lifecycle history, without creating a manual override. Replay does not reset a stage. Existing compatible promotion ABCD remains until financial rating; stale grades from testing or incompatible grades are cleared with the previous value in the audit reason.
- The local transactional cycle invokes this writer, counts a stage change, and does not rate a competing pre-transition stage. Caller owns the transaction. No new migration, production endpoint, task registration, or external API request.
- Remaining gates: live new-product write hooks, actual WFS receipt source, compliant infringement disposal, automatic result-reversal reconciliation, ordinary forced-clearance method configuration, unconfirmed V3 rule-policy options, PostgreSQL integration and task-center activation. These are not marked complete by local unit tests or a frontend build. Existing V2 production path is not switched.
