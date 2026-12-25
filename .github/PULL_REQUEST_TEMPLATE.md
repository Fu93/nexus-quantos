## Summary

- What changed and why?

## Quantitative & Fail-Closed Checklist

- [ ] **No fabricated data**: Missing market/fundamental feeds fail closed (`DATA_UNAVAILABLE` or explicit exception).
- [ ] **Financial invariants preserved**: Asset conservation, 2% risk cap, statutory taxes/fees, frequency consistency, zero look-ahead PIT.
- [ ] **Security & hygiene**: Zero `ssl.CERT_NONE`, zero raw `sqlite3.connect`, zero `pickle.load`/`eval`/`exec`, zero emojis.
- [ ] **Tests added/updated**: Verified with `python -m pytest tests/ -m "not live_data" -q` and CI static gates (`tools/audit_*.py`).
