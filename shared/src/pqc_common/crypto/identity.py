"""Device identity: ECDSA P-256 keys and certificates from a local CA.

Authentication stays classical on purpose (spec decision of 2026-11-10): ML-KEM only
establishes keys, it does not sign. A future quantum attacker could forge these
signatures, which is why ML-DSA is listed as the next step.

The PKI is a directory, created on first run:

    pki/ca.key, pki/ca.crt            the local CA
    pki/nodes/<NAME>.key, .crt        one per meter, plus GATEWAY and FASTAPI
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

CURVE = ec.SECP256R1()
SIGNATURE_HASH = hashes.SHA256()
CA_COMMON_NAME = "PQC Edge Demo CA"
_CERT_DAYS = 365
_CA_DAYS = 3650


class IdentityError(Exception):
    """A certificate is missing, expired, not ours, or does not match the claimed name."""


@dataclass(frozen=True)
class Identity:
    """One node's own key and certificate, plus the CA it trusts."""

    name: str
    private_key: ec.EllipticCurvePrivateKey
    certificate_pem: str
    ca_certificate: x509.Certificate

    def sign(self, data: bytes) -> bytes:
        return self.private_key.sign(data, ec.ECDSA(SIGNATURE_HASH))

    def verify_peer(self, certificate_pem: str, expected_name: str) -> x509.Certificate:
        return verify_certificate(certificate_pem, expected_name, self.ca_certificate)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _name(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def _write_key(path: Path, key: ec.EllipticCurvePrivateKey) -> None:
    path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    path.chmod(0o600)


def _write_cert(path: Path, cert: x509.Certificate) -> None:
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def _create_ca(root: Path) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    key = ec.generate_private_key(CURVE)
    now = _now()
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name(CA_COMMON_NAME))
        .issuer_name(_name(CA_COMMON_NAME))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=_CA_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(key, SIGNATURE_HASH)
    )
    _write_key(root / "ca.key", key)
    _write_cert(root / "ca.crt", cert)
    return key, cert


def _load_ca(root: Path) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    key = serialization.load_pem_private_key((root / "ca.key").read_bytes(), password=None)
    cert = x509.load_pem_x509_certificate((root / "ca.crt").read_bytes())
    return key, cert  # type: ignore[return-value]


def _issue(root: Path, name: str, ca_key: ec.EllipticCurvePrivateKey, ca_cert: x509.Certificate) -> None:
    key = ec.generate_private_key(CURVE)
    now = _now()
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name(name))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=_CERT_DAYS))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(ca_key, SIGNATURE_HASH)
    )
    nodes = root / "nodes"
    _write_key(nodes / f"{name}.key", key)
    _write_cert(nodes / f"{name}.crt", cert)


def ensure_pki(root: Path, names: list[str]) -> Path:
    """Create the CA and any missing node certificates. Existing files are left alone."""
    root = Path(root)
    (root / "nodes").mkdir(parents=True, exist_ok=True)
    if (root / "ca.key").exists() and (root / "ca.crt").exists():
        ca_key, ca_cert = _load_ca(root)
    else:
        ca_key, ca_cert = _create_ca(root)
    for name in names:
        if not (root / "nodes" / f"{name}.crt").exists() or not (root / "nodes" / f"{name}.key").exists():
            _issue(root, name, ca_key, ca_cert)
    return root


def load_identity(root: Path, name: str) -> Identity:
    root = Path(root)
    key_path, cert_path = root / "nodes" / f"{name}.key", root / "nodes" / f"{name}.crt"
    if not key_path.exists() or not cert_path.exists():
        raise IdentityError(f"no certificate for {name} in {root}. Run ensure_pki first")
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    return Identity(
        name=name,
        private_key=key,  # type: ignore[arg-type]
        certificate_pem=cert_path.read_text(),
        ca_certificate=x509.load_pem_x509_certificate((root / "ca.crt").read_bytes()),
    )


def verify_certificate(certificate_pem: str, expected_name: str, ca_certificate: x509.Certificate) -> x509.Certificate:
    """Check the certificate is in date, signed by our CA, and names the peer it claims to be."""
    try:
        cert = x509.load_pem_x509_certificate(certificate_pem.encode())
    except Exception as exc:
        raise IdentityError("certificate is not readable") from exc

    now = _now()
    if not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc:
        raise IdentityError(f"certificate for {expected_name} is outside its validity window")
    if cert.issuer != ca_certificate.subject:
        raise IdentityError("certificate was not issued by the trusted CA")
    try:
        ca_certificate.public_key().verify(  # type: ignore[call-arg]
            cert.signature, cert.tbs_certificate_bytes, ec.ECDSA(cert.signature_hash_algorithm)
        )
    except Exception as exc:
        raise IdentityError("certificate signature does not verify against the CA") from exc

    common_names = [a.value for a in cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)]
    if expected_name not in common_names:
        raise IdentityError(f"certificate names {common_names} but the peer claims to be {expected_name}")
    return cert


def verify_signature(certificate: x509.Certificate, signature: bytes, data: bytes) -> None:
    try:
        certificate.public_key().verify(signature, data, ec.ECDSA(SIGNATURE_HASH))  # type: ignore[call-arg]
    except Exception as exc:
        raise IdentityError("handshake signature does not verify") from exc
