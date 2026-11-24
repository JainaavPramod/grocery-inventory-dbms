import ssl

for attr in ("PROTOCOL_TLSv1", "PROTOCOL_TLSv1_1", "PROTOCOL_TLSv1_2"):
    if not hasattr(ssl, attr):
        setattr(ssl, attr, getattr(ssl, "PROTOCOL_TLS", None))
