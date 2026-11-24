"""Backend package for the Grocery Inventory Management & Analysis System."""

import ssl

# Python 3.15 + mysql-connector-python compatibility shim (runs before any mysql.connector import)
for _attr in ("PROTOCOL_TLSv1", "PROTOCOL_TLSv1_1", "PROTOCOL_TLSv1_2"):
    if not hasattr(ssl, _attr):
        setattr(ssl, _attr, getattr(ssl, "PROTOCOL_TLS", None))

