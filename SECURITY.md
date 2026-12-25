# Security Policy

## Supported Versions

| Version | Supported | Security Audit Status |
|---|---|---|
| `v2.0.x` (`main`) | Yes | Active (CI-enforced Ruff security lint, zero `ssl.CERT_NONE`, zero `pickle.load`/`eval`/`exec`, pure-ASGI auth, 2 MiB body cap, rate limiting, sanitized 500s) |
| `v1.2.x` | Security fixes only | Superseded by `v2.0.0` |
| `< 1.2.0` | No | Unsupported |

## Reporting a Vulnerability

If you discover a security issue in Nexus QuantOS (for example in `api/auth.py`, `api/services/terminal_symbol_guard.py`, WebSocket/SSE streams, or any input-handling endpoint), please open a **private GitHub Security Advisory** via the repository Security tab or contact the maintainer (`@Fu93`) directly rather than posting exploit details in a public issue.

- **Acknowledgement target**: within 48 hours.
- **Triage & fix target**: within 7 days for high/critical defects.

## Built-In Security Boundaries

- **Fail-Closed Two-Tier Pure-ASGI Authentication (`api/auth.py`)**: Binding to non-loopback interfaces (such as `0.0.0.0`) refuses startup (`ApiBindRefused`) unless `QUANTOS_API_TOKEN` is configured. All HTTP and WebSocket scopes are verified with constant-time `secrets.compare_digest`. Auth middleware installation is strictly fail-closed (`app.py`).
- **Strict TLS Certificate Verification**: Production HTTP fetchers across `core/`, `api/`, `pipelines/`, and `tools/` enforce standard TLS verification (`0` active `ssl.CERT_NONE` or `check_hostname = False` bypasses, guarded by `tests/test_wave4_deep_hardening.py`).
- **Allowlisted Static Serving & Security Headers**: `/static/*` serves only allowlisted terminal assets (`shared.css`, `terminal_fdc3.js`, `vendor/*`) and never exposes `frontend/app/src/`. All HTTP responses include `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, and `Referrer-Policy: strict-origin-when-cross-origin`.
- **No Unsafe Deserialization or Shell Execution**: Production API and ML paths avoid `pickle.load()`, `eval()`, `exec()`, and `shell=True`, using Parquet, JSON, SQLite WAL via `core/db_helper.py`, and native XGBoost/LightGBM serializers.
- **No Hardcoded Credentials**: API keys and notification tokens (`QUANTOS_API_TOKEN`, `LINE_*`, etc.) are loaded strictly from environment variables.
