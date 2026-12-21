# Security Policy

## Reporting a Vulnerability

If you discover a security issue in Nexus QuantOS (for example in `api/auth.py`, `api/services/terminal_symbol_guard.py`, or any input-handling endpoint), please open a private GitHub Security Advisory or contact the repository maintainer directly rather than posting exploit details in a public issue.

## Built-In Security Boundaries

- **Two-Tier Pure-ASGI Authentication (`api/auth.py`)**: Binding to non-loopback interfaces (such as `0.0.0.0`) refuses startup unless `QUANTOS_API_TOKEN` is configured. All HTTP and WebSocket scopes are verified with constant-time `secrets.compare_digest`.
- **No Unsafe Deserialization**: Production API and ML paths avoid `pickle.load()` and `eval()`/`exec()`, using Parquet, JSON, and native LightGBM model serialization instead.
- **No Hardcoded Credentials**: API keys and notification tokens (`LINE_*`, `QUANTOS_API_TOKEN`, etc.) are loaded strictly from environment variables.
