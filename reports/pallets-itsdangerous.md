# Repository report: pallets-itsdangerous

- Source: https://github.com/pallets/itsdangerous
- Model: grok-4.7
- Tokens: 22,516 in / 9,024 out
- Cost: $0.0974

## Summary

ItsDangerous is a Pallets Python library for sending data through untrusted environments and reading it back only if it has not been altered. Callers sign a payload with a secret key (optionally with a salt, a timestamp, and URL-safe encoding) and later verify that signature before trusting the data. The README targets application developers who need tokens such as a user id passed between web requests. Serialization is pluggable (JSON by default); URL-safe helpers can zlib-compress large payloads. The declared version is `2.3.0.dev`, Python `>=3.10`, BSD-3-Clause, with no runtime third-party dependencies listed in `pyproject.toml`.

## Architecture

There is no CLI or service. The public entry point is `src/itsdangerous/__init__.py`, which re-exports encoders, exceptions, `Signer`, `Serializer`, timed variants, and URL-safe variants.

Signing lives in `src/itsdangerous/signer.py`. `Signer` turns one or more secret keys into a key list (`_make_keys_list`), derives a signing key (`concat`, `django-concat`, `hmac`, or `none`), and attaches an HMAC (`HMACAlgorithm`, default SHA-1 via `_lazy_sha1`) or a caller-supplied `SigningAlgorithm`. `sign` appends `sep` plus a URL-safe base64 signature; `unsign` splits on the last separator, checks keys newest-first with `hmac.compare_digest`, and raises `BadSignature` with the raw payload attached.

`src/itsdangerous/serializer.py` wraps that. `dumps` runs `dump_payload` (default `json.dumps`, plus `serializer_kwargs`), signs the bytes, and returns text or bytes depending on `is_text_serializer`. `loads` walks `iter_unsigners` (primary signer, then `fallback_signers`) and `load_payload`. `loads_unsafe` / `load_unsafe` return `(valid, payload)` without treating a bad signature as fatal.

`src/itsdangerous/timed.py` subclasses this. `TimestampSigner.sign` inserts a base64-encoded Unix timestamp before the signature. `unsign` checks `max_age` and raises `SignatureExpired` (including when the timestamp is in the future). `TimedSerializer.loads` always unsigns with `return_timestamp=True` and can return `(payload, datetime)`.

`src/itsdangerous/url_safe.py` mixes in compression and encoding. `dump_payload` JSON-dumps via `_CompactJSON` (`src/itsdangerous/_json.py`), zlib-compresses when that is shorter, URL-safe-base64-encodes, and prefixes `.` if compressed. `load_payload` reverses that, then calls `Serializer.load_payload`. `URLSafeSerializer` and `URLSafeTimedSerializer` are the classes shown in the README.

Shared helpers are `src/itsdangerous/encoding.py` (`want_bytes`, URL-safe base64, int/bytes for timestamps) and `src/itsdangerous/exc.py` (`BadData` and subclasses). Docs are a separate Sphinx app (`docs/conf.py`); tests enter through pytest on `tests/` (`pyproject.toml`).

## Tech stack

- Language: Python `>=3.10` (`pyproject.toml`). Implementation uses the stdlib (`hmac`, `hashlib`, `json`, `zlib`, `base64`, `struct`). No `[project.dependencies]` are declared.
- Build: `flit_core<4` (`flit_core.buildapi`). Lockfile and installer: `uv` (`uv.lock`, `uv sync`, `uv run`, `uv build`).
- Tests: pytest (`filterwarnings = ["error"]`), freezegun, tox with `tox-uv`. CI matrix in `.github/workflows/tests.yaml` covers CPython 3.10–3.13, Windows, macOS, and PyPy 3.11.
- Lint and types: ruff and pre-commit (`.pre-commit-config.yaml`); mypy (`strict`) and pyright (`standard`) on `src` only.
- Docs: Sphinx, `pallets-sphinx-themes`, `sphinxcontrib-log-cabinet`, `sphinx-autobuild`; Read the Docs via `.readthedocs.yaml`.
- CI: GitHub Actions (tests, pre-commit, tag publish to PyPI, lock-threads). Dev environment: `.devcontainer/devcontainer.json`.

## Risks and smells

- `pyproject.toml` sets `[tool.coverage.run] source = ["jinja2", "tests"]`. That is the wrong package name, so a coverage run would not measure `itsdangerous`. `coverage` / `pytest-cov` are also absent from the `tests` dependency group, and `.github/workflows/tests.yaml` only runs pytest, so this config is both incorrect and unused.
- `src/itsdangerous/url_safe.py`: `URLSafeSerializerMixin.load_payload` accepts `serializer` as a keyword-only argument, then calls `super().load_payload(json, *args, **kwargs)` without forwarding that argument. A positional extra still lands in `*args`; `serializer=` is dropped, so the override documented on `Serializer.load_payload` does not apply to URL-safe types.
- `src/itsdangerous/encoding.py`: `base64_decode` coerces input with `want_bytes(..., encoding="ascii", errors="ignore")`, so non-ASCII characters are stripped before decode instead of rejected. Invalid tokens can be silently altered before `urlsafe_b64decode` runs.
- `src/itsdangerous/exc.py` defines and `src/itsdangerous/__init__.py` exports `BadHeader`, but none of the modules under `src/itsdangerous/` raise it. The class docstring describes header-bearing serializers that are not present in this tree.
- `.devcontainer/on-create-command.sh` installs uv with `curl | sh`, then runs `pre-commit install` after `uv sync`. `pre-commit` is a dev-group tool installed into `.venv`; the script never activates that env or uses `uv run`, so hook install can fail even when sync succeeded.

## Suggested first issues

1. **Point coverage at `itsdangerous`**
   Change `[tool.coverage.run] source` in `pyproject.toml` from `jinja2` to `itsdangerous` and align `[tool.coverage.paths]` if needed. Note in the same change that CI currently does not invoke coverage, so either wire a tox/pytest coverage command or drop the unused config.

2. **Forward `serializer` from the URL-safe loader**
   In `URLSafeSerializerMixin.load_payload`, pass the `serializer` keyword through to `Serializer.load_payload` after base64/zlib decoding. Add a test in `tests/test_itsdangerous/test_url_safe.py` that a custom serializer given as `serializer=` is the one that actually loads the payload.

3. **Fix devcontainer hook install**
   Update `.devcontainer/on-create-command.sh` so pre-commit is installed with `uv run pre-commit install --install-hooks` (or an activated `.venv`). Keep the change limited to making the existing `onCreateCommand` succeed after `uv sync`.
