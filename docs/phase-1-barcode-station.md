# Barcode-first inventory station

The first release uses the existing USB barcode scanner and Grocy as the stock
system of record. RFID, UHF inference, and other automatic location detection
are optional Phase 2 hardware experiments, not prerequisites to reliable stock
management.

## Everyday workflow

- Add a grocery batch: set Add, quantity and a location once, then scan items.
- Consume: set Remove, scan, and show the confirmed amount and location.
- Count stock: choose Set deliberately and confirm exact quantities, including zero.
- Unknown barcode: queue a review with its original operation; allow further
  scans, confirm product identity later, and apply only once when safe.
- Check recent transactions and reconcile ambiguous or erroneous stock writes.

## Delivery order

1. **Device receipt foundation:** optional client request UUID, atomic claim in
   SQLite, per-device identity, payload conflict checks, stable replay status,
   durable dismissed receipts, legacy compatibility. This change is tested with
   a mock Grocy and the actual authenticated `/scanner/scan` HTTP route.
2. **Continuous scanning (opt-in software path):** persist each captured operation with its UUID before
   sending, deliver serially from the durable local outbox, preserve the mode,
   quantity and location from scan time, and distinguish a transport retry from
   a new physical item. Gate replay on server support. If a response is ambiguous,
   reconcile with the original receipt rather than reapplying the operation.
3. **Station feedback:** the opt-in path now reports ready, queued, processing, accepted, review, and reconciliation states in console output and sends periodic idle heartbeats. Display UX and physical USB reconnect validation remain next.
4. **Stock details:** capture expiry where relevant, provide deliberate corrections
   and batch reviews, and keep Grocy stock authoritative rather than maintaining
   a competing inventory database.
5. **Acceptance test:** isolated Grocy test instance, same USB scanner client and
   a queue test across disconnect/restart. Validate 20 mixed items, intentional
   duplicate barcode scans, unknown products, add/remove/set, storage locations,
   and interrupted acknowledgments. No real household stock changes until the
   user is ready to test.

## Limits of the receipt contract

When an old client omits `request_id`, the server creates a new ID as before.
A new UUID signifies a new physical operation. The server's atomic receipt
claim prevents duplicate processing of the same ID; it does not make Grocy's
separate database transaction and the local receipt update one transaction.
A stuck `processing` receipt or a failed stock write may need human review.
Never blindly retry a Grocy operation after an ambiguous failure. The opt-in outbox retries only the original receipt after validating the server protocol; it will not automatically resubmit failed Grocy writes. A stuck processing receipt holds the queue until the original operation is reconciled. Blocked receipts must be reviewed manually, never cleared by deleting the queue file. Physical validation is still required.

Phase 2 can plug a location resolver into the established workflow without
changing its barcode, stock, or receipt semantics.
