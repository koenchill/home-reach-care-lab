"""Key management (ID-2, ID-3): `keyring` holds signing and verification keys, `claims` issues job claims.

Nothing is imported here on purpose: both modules also run as command-line tools (`python -m homereach.security.keyring`), and importing
them from the package would load them twice."""
