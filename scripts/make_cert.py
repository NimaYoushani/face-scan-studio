#!/usr/bin/env python3
"""Create the HTTPS certificate a phone browser needs before it allows the camera (spec section 28).

    python scripts/make_cert.py                       # LAN addresses of this PC + localhost; mkcert if installed, else built-in
    python scripts/make_cert.py 192.168.1.23 pc.local # add addresses / names
    python scripts/make_cert.py --builtin             # never use mkcert
    python scripts/make_cert.py --mkcert --install-ca # use mkcert and run `mkcert -install` first

Output (folder `certificates/`, found automatically by scripts/run_server.py):
    facescan.pem, facescan-key.pem   the server certificate and its private key
    facescan-ca.crt                  the root CA certificate: install THIS ONE on the phone (public, safe to send)

Two ways, same result for the phone ("trust the root, then every certificate it signed is trusted"):
  * mkcert (the spec's recommendation) when it is on the PATH;
  * a small built-in local CA made with the `cryptography` package - for PCs where mkcert cannot be installed.
    Its private key lives in  ~/.facescan-studio/ca/  (NOT in the project folder, so sharing the project does not
    share it) and the CA is restricted by X.509 name constraints to private-network addresses, localhost and *.local:
    even a stolen key could not issue a certificate for a public web site.
When the PC's address changes (new Wi-Fi, new DHCP lease) run this script again: the phone keeps trusting the same root.
"""
from __future__ import annotations

import argparse
import ipaddress
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

CERT_NAME, CA_CERT_NAME = "facescan", "facescan-ca.crt"
CA_YEARS, LEAF_DAYS = 10, 397                                  # 397 d: the longest lifetime every phone OS accepts happily
PRIVATE_NETS = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16",
    "::1/128", "fc00::/7", "fe80::/10")]
HOSTNAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")


class CertError(RuntimeError):
    pass


def _console_safe() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


# ------------------------------------------------------------------------------------------------ names
def classify_names(names: list[str], *, restrict_to_private: bool, skip_invalid: bool = False
                   ) -> tuple[list[str], list[str], list[str]]:
    """Split into (IP literals, DNS names, skipped).  With `restrict_to_private` (the built-in CA) anything outside the CA's
    scope is refused: only private/loopback IPs, `localhost`, `*.localhost` and `*.local` are allowed.  A refused name raises
    CertError, or - with `skip_invalid`, used for the automatically detected addresses - is reported in `skipped`."""
    ips: list[str] = []
    dns: list[str] = []
    skipped: list[str] = []

    def refuse(message: str) -> None:
        if not skip_invalid:
            raise CertError(message)
        skipped.append(message)

    for raw in names:
        n = raw.strip().lower().strip("[]")
        if not n:
            continue
        try:
            ip = ipaddress.ip_address(n)
        except ValueError:
            if not HOSTNAME_RE.match(n):
                refuse(f"'{raw}' is not a valid IP address or host name")
            elif restrict_to_private and not (n == "localhost" or n.endswith(".localhost") or n.endswith(".local")):
                refuse(f"'{raw}': the built-in CA only signs localhost, *.local and private IP addresses (use mkcert for other names)")
            elif n not in dns:
                dns.append(n)
            continue
        if restrict_to_private and not any(ip in net for net in PRIVATE_NETS):
            refuse(f"'{raw}' is not a private-network address; the built-in CA signs only private addresses (use mkcert for it)")
        elif str(ip) not in ips:
            ips.append(str(ip))
    return ips, dns, skipped


def detected_names() -> list[str]:
    """LAN addresses of this PC (first = the one the phone will most likely use), loopback and localhost."""
    from app.api.common import lan_ips
    return [*lan_ips(), "127.0.0.1", "::1", "localhost"]


# ------------------------------------------------------------------------------------------------ built-in CA
def _crypto():
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    except ImportError as exc:                                               # pragma: no cover
        raise CertError("the built-in CA needs the 'cryptography' package: pip install cryptography") from exc
    return x509, hashes, serialization, ec, ExtendedKeyUsageOID, NameOID


def _key_usage(x509, **on):
    flags = dict(digital_signature=False, content_commitment=False, key_encipherment=False, data_encipherment=False,
                 key_agreement=False, key_cert_sign=False, crl_sign=False, encipher_only=False, decipher_only=False)
    flags.update(on)
    return x509.KeyUsage(**flags)


def _write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)        # owner-only from the first byte (POSIX)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def create_ca(*, now: Optional[datetime] = None):
    """New root CA (ECDSA P-256), name-constrained to private networks. Returns (certificate, private_key)."""
    x509, hashes, _, ec, _, NameOID = _crypto()
    now = now or datetime.now(timezone.utc)
    key = ec.generate_private_key(ec.SECP256R1())
    host = (os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME") or "this PC")[:40]
    name = x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "FaceScan Studio (local development)"),
                      x509.NameAttribute(NameOID.COMMON_NAME, f"FaceScan Studio local CA ({host})")])
    permitted = [x509.DNSName("localhost"), x509.DNSName("local"),
                 *[x509.IPAddress(n) for n in PRIVATE_NETS]]
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=365 * CA_YEARS))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(_key_usage(x509, key_cert_sign=True, crl_sign=True), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            # Not marked critical on purpose: every current browser/OS enforces it anyway, and an old client that does
            # not know the extension then still trusts the CA instead of failing with an opaque error.
            .add_extension(x509.NameConstraints(permitted_subtrees=permitted, excluded_subtrees=None), critical=False)
            .sign(key, hashes.SHA256()))
    return cert, key


def issue_leaf(ca_cert, ca_key, ips: list[str], dns: list[str], *, days: int = LEAF_DAYS, now: Optional[datetime] = None):
    """Server certificate for `ips` + `dns`, signed by the CA. Returns (certificate, private_key)."""
    x509, hashes, _, ec, ExtendedKeyUsageOID, NameOID = _crypto()
    if not ips and not dns:
        raise CertError("no address or name to issue the certificate for")
    now = now or datetime.now(timezone.utc)
    key = ec.generate_private_key(ec.SECP256R1())
    sans: list = [x509.DNSName(n) for n in dns] + [x509.IPAddress(ipaddress.ip_address(i)) for i in ips]
    subject = x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "FaceScan Studio (local development)"),
                         x509.NameAttribute(NameOID.COMMON_NAME, (dns or ips)[0])])
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(ca_cert.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=days))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(_key_usage(x509, digital_signature=True), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    return cert, key


def load_or_create_ca(ca_dir: Path, *, now: Optional[datetime] = None) -> tuple[object, object, bool]:
    """(ca_cert, ca_key, created). An existing CA is reused (the phone keeps trusting it) unless it expires within 30 days."""
    x509, _, serialization, _, _, _ = _crypto()
    cert_path, key_path = ca_dir / "facescan-ca.crt", ca_dir / "facescan-ca.key"
    now = now or datetime.now(timezone.utc)
    if cert_path.is_file() and key_path.is_file():
        try:
            cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
            key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
            if cert.not_valid_after_utc - now > timedelta(days=30):
                return cert, key, False
        except (ValueError, TypeError):
            pass                                                              # unreadable -> make a new one
    cert, key = create_ca(now=now)
    ca_dir.mkdir(parents=True, exist_ok=True)
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    _write_private(key_path, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
    return cert, key, True


def make_builtin(out_dir: Path, ca_dir: Path, ips: list[str], dns: list[str], *, days: int = LEAF_DAYS) -> dict:
    x509, _, serialization, _, _, _ = _crypto()
    ca_cert, ca_key, created = load_or_create_ca(ca_dir)
    leaf, leaf_key = issue_leaf(ca_cert, ca_key, ips, dns, days=days)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{CERT_NAME}.pem").write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    _write_private(out_dir / f"{CERT_NAME}-key.pem", leaf_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (out_dir / CA_CERT_NAME).write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    return {"method": "built-in CA", "ca_created": created, "ca_dir": ca_dir, "expires": leaf.not_valid_after_utc,
            "ca_file": out_dir / CA_CERT_NAME}


# ------------------------------------------------------------------------------------------------ mkcert
def make_mkcert(out_dir: Path, ips: list[str], dns: list[str], *, install_ca: bool) -> dict:
    exe = shutil.which("mkcert")
    if not exe:
        raise CertError("mkcert is not installed (https://github.com/FiloSottile/mkcert) - or omit --mkcert to use the built-in CA")
    caroot = subprocess.run([exe, "-CAROOT"], capture_output=True, text=True, check=False).stdout.strip()
    root_pem = Path(caroot) / "rootCA.pem" if caroot else None
    if install_ca:
        subprocess.run([exe, "-install"], check=True)                         # asks the operating system for permission
    elif not (root_pem and root_pem.is_file()):
        raise CertError("mkcert has no root CA yet. Run  mkcert -install  once (or add --install-ca), then run this again.")
    out_dir.mkdir(parents=True, exist_ok=True)
    cert, key = out_dir / f"{CERT_NAME}.pem", out_dir / f"{CERT_NAME}-key.pem"
    res = subprocess.run([exe, "-cert-file", str(cert), "-key-file", str(key), *dns, *ips],
                         capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise CertError(f"mkcert failed: {(res.stderr or res.stdout).strip()}")
    try:
        os.chmod(key, 0o600)
    except OSError:
        pass
    ca_file = out_dir / CA_CERT_NAME
    root_pem = Path(subprocess.run([exe, "-CAROOT"], capture_output=True, text=True).stdout.strip()) / "rootCA.pem"
    if root_pem.is_file():
        shutil.copyfile(root_pem, ca_file)                                    # ONLY the public certificate, never rootCA-key.pem
    expires = None
    try:
        from cryptography import x509
        expires = x509.load_pem_x509_certificate(cert.read_bytes()).not_valid_after_utc
    except Exception:                                                          # noqa: BLE001 - informational only
        pass
    return {"method": "mkcert", "ca_created": False, "ca_dir": Path(caroot), "expires": expires, "ca_file": ca_file}


# ------------------------------------------------------------------------------------------------ main
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="make_cert.py", description="Create the HTTPS certificate for the phone camera.",
                                epilog=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("names", nargs="*", help="extra IP addresses / host names (the PC's LAN addresses and localhost are always included)")
    p.add_argument("--out", default=str(ROOT / "certificates"), help="output folder (default: ./certificates)")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--builtin", action="store_true", help="use the built-in local CA even if mkcert is installed")
    group.add_argument("--mkcert", action="store_true", help="require mkcert")
    p.add_argument("--install-ca", action="store_true", help="mkcert only: run `mkcert -install` first")
    p.add_argument("--ca-dir", default=str(Path.home() / ".facescan-studio" / "ca"),
                   help="built-in CA only: where the CA and its private key are kept (default: ~/.facescan-studio/ca)")
    p.add_argument("--days", type=int, default=LEAF_DAYS, help=f"built-in CA only: certificate lifetime (default {LEAF_DAYS})")
    return p


def main(argv: Optional[list[str]] = None) -> int:
    _console_safe()
    a = build_parser().parse_args(argv)
    use_mkcert = a.mkcert or (not a.builtin and shutil.which("mkcert") is not None)
    try:
        restrict = not use_mkcert
        ips, dns, skipped = classify_names(detected_names(), restrict_to_private=restrict, skip_invalid=True)
        extra_ips, extra_dns, _ = classify_names(a.names, restrict_to_private=restrict)
        ips += [i for i in extra_ips if i not in ips]
        dns += [d for d in extra_dns if d not in dns]
        out = Path(a.out)
        info = (make_mkcert(out, ips, dns, install_ca=a.install_ca) if use_mkcert
                else make_builtin(out, Path(a.ca_dir), ips, dns, days=a.days))
    except CertError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    def rel(p: Path) -> str:
        try:
            return str(Path(p).resolve().relative_to(ROOT))
        except ValueError:
            return str(p)

    for message in skipped:
        print(f"warning: skipped {message}", file=sys.stderr)
    print(f"\nCertificate created with {info['method']}.")
    print(f"  files    {rel(out / (CERT_NAME + '.pem'))}  +  {rel(out / (CERT_NAME + '-key.pem'))}")
    print(f"  valid for  {', '.join(dns + ips)}")
    if not any(not ipaddress.ip_address(i).is_loopback for i in ips):
        print("  WARNING  no LAN address in the certificate - the phone cannot use it. Pass the PC's address, e.g.\n"
              "           python scripts/make_cert.py 192.168.1.23")
    if info.get("expires"):
        print(f"  expires  {info['expires']:%Y-%m-%d}")
    if info["method"] == "built-in CA":
        print(f"  CA key   {info['ca_dir']}  ({'NEW root - install it on the phone again' if info['ca_created'] else 'existing root reused'})")
    print("\nOn the PHONE (once): install the root certificate  " + rel(info["ca_file"]))
    print("  iPhone : send the file to the phone (AirDrop, Telegram, e-mail) -> open it -> Settings > 'Profile Downloaded' > Install;")
    print("           then Settings > General > About > Certificate Trust Settings > switch the root on.")
    print("  Android: send the file -> Settings > Security (or 'Security & privacy') > More > Encryption & credentials >")
    print("           Install a certificate > CA certificate. (menu names differ per phone)")
    if info["method"] == "built-in CA":
        print("On this PC (optional, removes the browser warning on the dashboard): trust the same file")
        print("  Windows: double-click it > Install Certificate > Trusted Root Certification Authorities.")
        print("  macOS: Keychain Access > import > set 'Always Trust'.  Firefox keeps its own list (Settings > Certificates).")
    print("\nThen start the server:  python scripts/run_server.py\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
