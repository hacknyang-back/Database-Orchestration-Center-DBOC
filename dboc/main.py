"""Entry point: `python -m dboc.main` — serves HTTPS on the configured port (default 8004)."""
from __future__ import annotations

import datetime
import ipaddress
import logging
import os
import socket

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from .app import create_app
from .config import settings


def ensure_tls(s=settings) -> tuple[str, str]:
    """Self-signed certificate generated on first start (replace cert.pem/key.pem to use your own)."""
    d = s.tls_dir
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    cert, key = d / "cert.pem", d / "key.pem"
    if cert.exists() and key.exists():
        return str(cert), str(key)
    k = ec.generate_private_key(ec.SECP256R1())
    names = [x509.DNSName("localhost"), x509.DNSName(socket.gethostname()),
             x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.IPAddress(ipaddress.ip_address(s.controller_ip))]
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"HackNyang DBOC {s.controller_ip}")])
    now = datetime.datetime.now(datetime.timezone.utc)
    c = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(k.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
         .not_valid_after(now + datetime.timedelta(days=825))
         .add_extension(x509.SubjectAlternativeName(names), critical=False)
         .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
         .sign(k, hashes.SHA256()))
    fd = os.open(str(key), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    cert.write_bytes(c.public_bytes(serialization.Encoding.PEM))
    return str(cert), str(key)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cert, key = ensure_tls()
    app = create_app()
    uvicorn.run(app, host=settings.listen_host, port=settings.listen_port, ssl_certfile=cert, ssl_keyfile=key,
                proxy_headers=False, server_header=False, log_level="info")


if __name__ == "__main__":
    main()
