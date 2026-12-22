# Changelog

All notable changes to this project will be documented in this file.

This project follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Admin dashboard UI (`/admin.html`) with overview, entries, audit log sections

### Changed

- QR code PNG is written with the standard library; Pillow is no longer a dependency
  (advisory CVE-2026-137940 has no fixed release)

## [1.1.0] - 2026-12-04

### Security Fixes

- Fixed password leakage in URL query parameter by migrating to `X-Clip-Password` header
- Added CSRF protection on all POST endpoints
- Added rate limiting on admin login (5 requests per minute, configurable)
- Added database index on `audit_log` table for improved query performance
- Removed duplicate configuration settings that could cause confusion

### Added

- Password header middleware for secure auth transmission
- CSRF middleware with `Referer`/`Origin` validation
- Audit logging with dedicated `audit_log` table and index
- Admin audit endpoint (`GET /admin/audit`)
- GitHub Actions CI/CD pipeline (test, security scan, Docker build, deploy)
- Docker `HEALTHCHECK` instruction for container monitoring
- Admin session query param cleanup on logout
- Configurable settings moved from hardcoded constants into `config.py`

### Improved

- Path traversal sanitization using `pathlib.PurePath`
- QR code readability improved with `box_size=10, border=4`
- Removed redundant database query in `delete_item` flow
- Consolidated password auth into shared `_authorized_item()` helper
- Constants migrated to configurable settings in `config.py`

### Fixed

- Code length mismatch between docs (12) and implementation (6)
- Duplicate `max_upload_bytes` in `config.py`
- Admin session not cleaned when using query param tokens
- Removed redundant database query in `delete_item` flow
- Updated QR code mock tests for new box and border parameters

### Testing

- Added 7 new tests covering audit table, index, CRUD, and admin audit endpoint
- All 87 tests passing (80 original + 7 new)
- 10.89s total test execution time

## [1.0.0] - 2024-01-15

### Initial Release

- Open-source self-hosted cross-device clipboard
- Support for text, image, and file uploads
- 6-digit numeric retrieval codes
- Configurable expiry (30 seconds to 24 hours)
- One-shot burn-after-read support
- MinIO or local disk storage backends
- Optional password protection
- Rate limiting per endpoint
- SQL injection prevention
- Executable file rejection via magic bytes detection
- Security headers (CSP, HSTS, X-Frame-Options)
- Docker Compose deployment
- Full test suite (80 tests)
