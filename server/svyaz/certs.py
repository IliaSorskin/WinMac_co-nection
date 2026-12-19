"""Локальный центр сертификации и сертификат сервиса для работы в LAN (раздел 3.2 п. 3).

Закрытые ключи остаются на компьютере врача в каталоге certs/ (исключён из Git).
Пациентскому устройству передаётся только ca.crt и его отпечаток для сверки."""
from __future__ import annotations

import datetime as dt
import ipaddress
import os
import socket
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def _write_key(path: Path, key) -> None:
    data = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    path.write_bytes(data)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def fingerprint(cert_path: Path) -> str:
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    fp = cert.fingerprint(hashes.SHA256()).hex().upper()
    return ":".join(fp[i:i + 2] for i in range(0, len(fp), 2))


def ca_common_name() -> str:
    """Имя ЦС с именем компьютера, не длиннее 64 символов (предел X.509 для CN)."""
    host = socket.gethostname().split(".")[0][:40] or "host"
    return f"Svyaz Local CA ({host})"[:64]


def ensure_ca(d: Path) -> tuple[Path, Path]:
    d.mkdir(parents=True, exist_ok=True)
    key_p, crt_p = d / "ca.key", d / "ca.crt"
    if key_p.exists() and crt_p.exists():
        return key_p, crt_p
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ca_common_name()),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Svyaz test stand")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=825))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True, content_commitment=False,
                                         key_encipherment=False, data_encipherment=False, key_agreement=False,
                                         encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    _write_key(key_p, key)
    crt_p.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key_p, crt_p


def ensure_server_cert(d: Path, ips: list[str], dns: list[str]) -> tuple[Path, Path]:
    ca_key_p, ca_crt_p = ensure_ca(d)
    key_p, crt_p = d / "server.key", d / "server.crt"
    want_ips = sorted(set(ips) | {"127.0.0.1"})
    want_dns = sorted(set(dns) | {"localhost"})
    if key_p.exists() and crt_p.exists():
        cert = x509.load_pem_x509_certificate(crt_p.read_bytes())
        try:
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            have_ips = sorted(str(i) for i in san.get_values_for_type(x509.IPAddress))
            have_dns = sorted(san.get_values_for_type(x509.DNSName))
            fresh = cert.not_valid_after_utc > dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=7)
            if have_ips == want_ips and have_dns == want_dns and fresh:
                return key_p, crt_p
        except x509.ExtensionNotFound:
            pass
    ca_key = serialization.load_pem_private_key(ca_key_p.read_bytes(), None)
    ca_crt = x509.load_pem_x509_certificate(ca_crt_p.read_bytes())
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.timezone.utc)
    san = [x509.IPAddress(ipaddress.ip_address(i)) for i in want_ips] + [x509.DNSName(n) for n in want_dns]
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, want_ips[0])]))
            .issuer_name(ca_crt.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=397))
            .add_extension(x509.SubjectAlternativeName(san), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    _write_key(key_p, key)
    crt_p.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key_p, crt_p


def lan_addresses() -> list[str]:
    found: list[str] = []
    try:
        import psutil  # type: ignore
        for addrs in psutil.net_if_addrs().values():
            for a in addrs:
                if a.family == socket.AF_INET:
                    found.append(a.address)
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    out = []
    for ip in found:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if a.is_private and not a.is_loopback and not a.is_link_local and ip not in out:
            out.append(ip)
    return out
