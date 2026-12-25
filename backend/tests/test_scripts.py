"""The command-line scripts: scripts/make_cert.py, scripts/run_server.py and scripts/download_model.py.

Everything that does not need the real internet or a real long-running server is tested:

make_cert     name rules, the certificate profiles, the name-constrained CA (a REAL TLS handshake, and OpenSSL refusing
              a certificate for a public name signed by the same CA), CA reuse/expiry, file layout and the rule that the CA's
              private key never lands in the project folder, the mkcert path (with a fake `mkcert`);
run_server    certificate discovery and inspection (expired / expiring / wrong address / no SAN / unreadable), the start-up
              checks and the banner (`--check`), the dashboard key handling, the WebSocket-library and port checks;
download_model  the bundle checks, install from a file / file:// URL / a local HTTP server, the error paths (404, an HTML
              page instead of the model, refused connection, wrong SHA-256, a damaged model) and the exit codes.
"""
from __future__ import annotations

import http.server
import logging
import os
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
import types
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("cryptography")
from cryptography import x509                                                       # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization                    # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec                            # noqa: E402
from cryptography.x509.oid import ExtendedKeyUsageOID                               # noqa: E402

from tests.support.scripts import ROOT, SCRIPTS, load_script                        # noqa: E402

PEM = serialization.Encoding.PEM


@pytest.fixture(scope="module")
def mc():
    return load_script("make_cert")


@pytest.fixture(scope="module")
def rs():
    return load_script("run_server")


@pytest.fixture(scope="module")
def dm():
    return load_script("download_model")


def cert_pem(cert) -> bytes:
    return cert.public_bytes(PEM)


def key_pem(key) -> bytes:
    return key.private_bytes(PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def san_from(cert) -> set[str]:
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return set(san.get_values_for_type(x509.DNSName)) | {str(i) for i in san.get_values_for_type(x509.IPAddress)}


def san_of(path: Path) -> set[str]:
    return san_from(x509.load_pem_x509_certificate(path.read_bytes()))


def without_which(module, monkeypatch, finder=lambda name: None) -> None:
    """Give a script module its own `shutil` whose `which` is `finder` (the real shutil is left alone)."""
    import shutil
    monkeypatch.setattr(module, "shutil", types.SimpleNamespace(which=finder, copyfile=shutil.copyfile))


@pytest.fixture()
def server_env():
    """FACESCAN_* variables are cleared for the test and everything the script sets is undone afterwards."""
    saved = dict(os.environ)
    for name in [k for k in os.environ if k.startswith("FACESCAN_")]:
        del os.environ[name]
    yield
    os.environ.clear()
    os.environ.update(saved)


# ==================================================================================================== --help
@pytest.mark.parametrize("script", ["make_cert", "run_server", "download_model", "make_sample_packages", "gen_data_dictionary"])
def test_every_script_prints_its_help(script):
    """Catches argparse help strings that crash the formatter (an unescaped % is the classic one)."""
    done = subprocess.run([sys.executable, str(SCRIPTS / f"{script}.py"), "--help"], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and done.stdout.startswith("usage:"), done.stdout + done.stderr
    assert done.stderr == ""


# ==================================================================================================== make_cert: names
@pytest.mark.parametrize("name", ["192.168.1.23", "10.0.0.5", "127.0.0.1", "172.16.5.5", "172.31.255.1", "100.64.1.1",
                                  "169.254.1.1", "::1", "fd00::1", "fe80::1", "localhost", "app.localhost", "pc.local"])
def test_builtin_ca_accepts_private_addresses_and_local_names(mc, name):
    ips, dns, skipped = mc.classify_names([name], restrict_to_private=True)
    assert len(ips) + len(dns) == 1 and skipped == []


@pytest.mark.parametrize("name", ["8.8.8.8", "93.184.216.34", "172.32.0.1", "11.0.0.1", "2001:4860:4860::8888",
                                  "example.com", "evil.local.example.com", "not a name", "-bad.local", "pc_1.local"])
def test_builtin_ca_refuses_public_and_invalid_names(mc, name):
    with pytest.raises(mc.CertError):
        mc.classify_names([name], restrict_to_private=True)
    ips, dns, skipped = mc.classify_names([name], restrict_to_private=True, skip_invalid=True)      # detected addresses: skip
    assert (ips, dns) == ([], []) and len(skipped) == 1


def test_names_are_normalised_deduplicated_and_split(mc):
    ips, dns, skipped = mc.classify_names(["192.168.1.23", " PC.LOCAL ", "[::1]", "localhost", "192.168.1.23", "pc.local", ""],
                                          restrict_to_private=True)
    assert (ips, dns, skipped) == (["192.168.1.23", "::1"], ["pc.local", "localhost"], [])


def test_mkcert_mode_does_not_restrict_names(mc):
    assert mc.classify_names(["example.com", "8.8.8.8"], restrict_to_private=False) == (["8.8.8.8"], ["example.com"], [])


# ==================================================================================================== make_cert: certificates
def test_ca_certificate_is_name_constrained_and_cannot_sign_further_cas(mc):
    now = datetime.now(timezone.utc)
    ca, key = mc.create_ca(now=now)
    assert ca.issuer == ca.subject and isinstance(key.curve, ec.SECP256R1)
    bc = ca.extensions.get_extension_for_class(x509.BasicConstraints)
    assert bc.critical and bc.value.ca and bc.value.path_length == 0
    ku = ca.extensions.get_extension_for_class(x509.KeyUsage)
    assert ku.critical and ku.value.key_cert_sign and ku.value.crl_sign and not ku.value.digital_signature
    nc = ca.extensions.get_extension_for_class(x509.NameConstraints).value
    assert nc.excluded_subtrees is None
    assert sorted(n.value for n in nc.permitted_subtrees if isinstance(n, x509.DNSName)) == ["local", "localhost"]
    assert {str(n.value) for n in nc.permitted_subtrees if isinstance(n, x509.IPAddress)} == {str(n) for n in mc.PRIVATE_NETS}
    assert 3640 <= (ca.not_valid_after_utc - now).days <= 3660


def test_leaf_certificate_profile(mc):
    ca, ca_key = mc.create_ca()
    leaf, _ = mc.issue_leaf(ca, ca_key, ["192.168.1.23", "::1"], ["pc.local"], days=100)
    leaf.verify_directly_issued_by(ca)                                          # signature and issuer name
    assert leaf.issuer == ca.subject
    bc = leaf.extensions.get_extension_for_class(x509.BasicConstraints)
    assert bc.critical and not bc.value.ca
    ku = leaf.extensions.get_extension_for_class(x509.KeyUsage).value
    assert ku.digital_signature and not ku.key_cert_sign
    assert list(leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value) == [ExtendedKeyUsageOID.SERVER_AUTH]
    assert san_from(leaf) == {"pc.local", "192.168.1.23", "::1"}
    assert (leaf.not_valid_after_utc - leaf.not_valid_before_utc) < timedelta(days=101)
    default, _ = mc.issue_leaf(ca, ca_key, ["10.0.0.5"], [])
    assert mc.LEAF_DAYS <= 398                                                       # the longest lifetime phone OSes accept
    assert (default.not_valid_after_utc - default.not_valid_before_utc).days <= 398
    with pytest.raises(mc.CertError):
        mc.issue_leaf(ca, ca_key, [], [])


def test_ca_is_reused_until_it_nearly_expires_or_is_damaged(mc, tmp_path):
    cert1, _, created1 = mc.load_or_create_ca(tmp_path)
    cert2, _, created2 = mc.load_or_create_ca(tmp_path)
    assert created1 and not created2 and cert1 == cert2                    # the phone keeps trusting the same root
    if os.name != "nt":
        assert stat.S_IMODE((tmp_path / "facescan-ca.key").stat().st_mode) == 0o600
    in_ten_years = datetime.now(timezone.utc) + timedelta(days=3640)       # < 30 days left -> a new root is made
    cert3, _, created3 = mc.load_or_create_ca(tmp_path, now=in_ten_years)
    assert created3 and cert3 != cert1
    (tmp_path / "facescan-ca.crt").write_text("garbage", encoding="utf-8")  # unreadable -> a new root, not a crash
    assert mc.load_or_create_ca(tmp_path)[2] is True


def test_builtin_files_and_the_ca_key_stays_out_of_the_project_folder(mc, tmp_path):
    out, ca_dir = tmp_path / "certificates", tmp_path / "ca"
    first = mc.make_builtin(out, ca_dir, ["192.168.1.23", "127.0.0.1"], ["localhost"])
    assert sorted(p.name for p in out.iterdir()) == ["facescan-ca.crt", "facescan-key.pem", "facescan.pem"]
    assert first["method"] == "built-in CA" and first["ca_created"] is True and first["ca_file"] == out / "facescan-ca.crt"
    ca_key = (ca_dir / "facescan-ca.key").read_bytes()
    assert [p.name for p in out.iterdir() if b"PRIVATE KEY" in p.read_bytes()] == ["facescan-key.pem"]   # the LEAF key only
    assert ca_key not in (out / "facescan-key.pem").read_bytes()
    if os.name != "nt":
        assert stat.S_IMODE((out / "facescan-key.pem").stat().st_mode) == 0o600
    ca = x509.load_pem_x509_certificate((out / "facescan-ca.crt").read_bytes())
    leaf = x509.load_pem_x509_certificate((out / "facescan.pem").read_bytes())
    leaf.verify_directly_issued_by(ca)
    leaf_key = serialization.load_pem_private_key((out / "facescan-key.pem").read_bytes(), password=None)
    assert leaf_key.public_key().public_numbers() == leaf.public_key().public_numbers()
    second = mc.make_builtin(out, ca_dir, ["192.168.1.99"], ["localhost"])           # the PC's address changed
    assert second["ca_created"] is False
    assert (out / "facescan-ca.crt").read_bytes() == cert_pem(ca)                  # same root as before
    assert san_of(out / "facescan.pem") == {"192.168.1.99", "localhost"}


def handshake(cert: Path, key: Path, ca_file: Path, hostname: str) -> str:
    """One real TLS handshake on 127.0.0.1 as a browser would do it (verification and host-name check on)."""
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(str(cert), str(key))
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(15)
    port = listener.getsockname()[1]

    def serve() -> None:
        try:
            conn, _ = listener.accept()
            try:
                with server_ctx.wrap_socket(conn, server_side=True) as tls:
                    tls.settimeout(3)
                    try:
                        tls.recv(1)
                    except OSError:
                        pass
            except (OSError, ssl.SSLError):
                pass                                                         # the client refused the certificate
        except OSError:
            pass
        finally:
            listener.close()

    threading.Thread(target=serve, daemon=True).start()
    client_ctx = ssl.create_default_context(cafile=str(ca_file))            # strict by default on Python 3.13
    with socket.create_connection(("127.0.0.1", port), timeout=15) as raw:
        with client_ctx.wrap_socket(raw, server_hostname=hostname) as tls:
            return tls.version()


def test_phone_style_tls_handshake_with_the_builtin_ca(mc, tmp_path):
    out = tmp_path / "out"
    mc.make_builtin(out, tmp_path / "ca", ["127.0.0.1", "10.1.2.3"], ["localhost", "pc.local"])
    for host in ("localhost", "127.0.0.1"):
        assert handshake(out / "facescan.pem", out / "facescan-key.pem", out / "facescan-ca.crt", host).startswith("TLSv1")


def test_the_ca_cannot_vouch_for_a_public_name_even_with_its_key(mc, tmp_path):
    """The point of the name constraints: someone who steals ~/.facescan-studio/ca still cannot impersonate a public site."""
    out = tmp_path / "out"
    mc.make_builtin(out, tmp_path / "ca", ["127.0.0.1"], ["localhost"])
    ca, ca_key, _ = mc.load_or_create_ca(tmp_path / "ca")
    for dns, ips, host in ((["example.com"], [], "example.com"), ([], ["8.8.8.8"], "8.8.8.8"),
                           (["bank.local.evil.com"], [], "bank.local.evil.com")):
        leaf, key = mc.issue_leaf(ca, ca_key, ips, dns)                       # issue_leaf itself does not check names
        (tmp_path / "evil.pem").write_bytes(cert_pem(leaf))
        (tmp_path / "evil-key.pem").write_bytes(key_pem(key))
        with pytest.raises(ssl.SSLCertVerificationError) as refused:
            handshake(tmp_path / "evil.pem", tmp_path / "evil-key.pem", out / "facescan-ca.crt", host)
        assert "permitted subtree violation" in refused.value.verify_message


def test_the_phone_would_refuse_an_expired_or_wrong_address_certificate(mc, tmp_path):
    out = tmp_path / "out"
    mc.make_builtin(out, tmp_path / "ca", ["127.0.0.1"], ["localhost"])
    ca, ca_key, _ = mc.load_or_create_ca(tmp_path / "ca")
    long_ago = datetime.now(timezone.utc) - timedelta(days=500)
    expired, key = mc.issue_leaf(ca, ca_key, ["127.0.0.1"], ["localhost"], days=100, now=long_ago)
    (tmp_path / "expired.pem").write_bytes(cert_pem(expired))
    (tmp_path / "expired-key.pem").write_bytes(key_pem(key))
    with pytest.raises(ssl.SSLCertVerificationError) as refused:
        handshake(tmp_path / "expired.pem", tmp_path / "expired-key.pem", out / "facescan-ca.crt", "localhost")
    assert "expired" in refused.value.verify_message
    elsewhere, key = mc.issue_leaf(ca, ca_key, ["10.1.2.3"], [])                # the PC got another address
    (tmp_path / "elsewhere.pem").write_bytes(cert_pem(elsewhere))
    (tmp_path / "elsewhere-key.pem").write_bytes(key_pem(key))
    with pytest.raises(ssl.SSLCertVerificationError):
        handshake(tmp_path / "elsewhere.pem", tmp_path / "elsewhere-key.pem", out / "facescan-ca.crt", "127.0.0.1")


# ==================================================================================================== make_cert: command line
def test_make_cert_command_line(mc, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mc, "detected_names", lambda: ["192.168.1.23", "127.0.0.1", "::1", "localhost", "8.8.8.8"])
    without_which(mc, monkeypatch)
    code = mc.main(["--out", str(tmp_path / "certs"), "--ca-dir", str(tmp_path / "ca"), "pc.local", "10.9.8.7"])
    out, err = capsys.readouterr()
    assert code == 0
    assert "Certificate created with built-in CA" in out and "install the root certificate" in out
    assert "python scripts/run_server.py" in out
    assert "skipped '8.8.8.8'" in err and "private-network" in err                  # a public address was detected: not signed
    assert san_of(tmp_path / "certs" / "facescan.pem") == {"192.168.1.23", "127.0.0.1", "::1", "localhost", "pc.local", "10.9.8.7"}
    assert (tmp_path / "ca" / "facescan-ca.key").is_file() and not (tmp_path / "certs" / "facescan-ca.key").exists()


def test_make_cert_command_line_errors(mc, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mc, "detected_names", lambda: ["127.0.0.1", "localhost"])
    without_which(mc, monkeypatch)
    args = ["--builtin", "--out", str(tmp_path / "certs"), "--ca-dir", str(tmp_path / "ca")]
    assert mc.main([*args, "8.8.8.8"]) == 2                                       # a refused name is an error, not a skip
    assert "private" in capsys.readouterr().err and not (tmp_path / "certs").exists()
    assert mc.main(["--mkcert", "--out", str(tmp_path / "certs")]) == 2
    assert "mkcert is not installed" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exclusive:                                  # --builtin and --mkcert exclude each other
        mc.main([*args, "--mkcert"])
    assert exclusive.value.code == 2


def test_make_cert_warns_when_no_lan_address_is_covered(mc, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mc, "detected_names", lambda: ["127.0.0.1", "localhost"])
    without_which(mc, monkeypatch)
    assert mc.main(["--out", str(tmp_path / "c"), "--ca-dir", str(tmp_path / "ca")]) == 0
    assert "WARNING  no LAN address" in capsys.readouterr().out


FAKE_MKCERT = """#!{python}
import os, pathlib, sys
args = sys.argv[1:]
caroot = pathlib.Path(os.environ["FAKE_CAROOT"])
if args == ["-CAROOT"]:
    print(caroot)
elif args == ["-install"]:
    caroot.mkdir(parents=True, exist_ok=True)
    (caroot / "rootCA.pem").write_text("PUBLIC ROOT CERTIFICATE")
    (caroot / "rootCA-key.pem").write_text("SECRET ROOT KEY")
elif os.environ.get("FAKE_FAIL"):
    sys.stderr.write("boom")
    sys.exit(1)
else:
    i, j = args.index("-cert-file"), args.index("-key-file")
    names = [a for k, a in enumerate(args) if k not in (i, i + 1, j, j + 1)]
    pathlib.Path(args[i + 1]).write_text("CERT FOR " + " ".join(names))
    pathlib.Path(args[j + 1]).write_text("LEAF KEY")
"""


@pytest.fixture()
def fake_mkcert(mc, tmp_path, monkeypatch):
    if os.name == "nt" or " " in sys.executable:
        pytest.skip("the fake mkcert is a POSIX shebang script")
    exe = tmp_path / "bin" / "mkcert"
    exe.parent.mkdir()
    exe.write_text(FAKE_MKCERT.format(python=sys.executable), encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("FAKE_CAROOT", str(tmp_path / "caroot"))
    monkeypatch.delenv("FAKE_FAIL", raising=False)
    without_which(mc, monkeypatch, lambda name: str(exe) if name == "mkcert" else None)
    monkeypatch.setattr(mc, "detected_names", lambda: ["192.168.1.23", "localhost"])
    return exe


def test_mkcert_path_copies_only_the_public_root(mc, tmp_path, fake_mkcert, capsys):
    out = tmp_path / "certs"
    assert mc.main(["--out", str(out), "--install-ca", "example.com", "8.8.4.4"]) == 0         # mkcert: any name is fine
    text = capsys.readouterr().out
    assert "Certificate created with mkcert" in text
    assert sorted(p.name for p in out.iterdir()) == ["facescan-ca.crt", "facescan-key.pem", "facescan.pem"]
    assert (out / "facescan-ca.crt").read_text(encoding="utf-8") == "PUBLIC ROOT CERTIFICATE"
    assert all("SECRET ROOT KEY" not in p.read_text(encoding="utf-8") for p in out.iterdir())    # never rootCA-key.pem
    names = (out / "facescan.pem").read_text(encoding="utf-8")
    for expected in ("192.168.1.23", "localhost", "example.com", "8.8.4.4"):
        assert expected in names


def test_mkcert_path_error_messages(mc, tmp_path, fake_mkcert, monkeypatch, capsys):
    assert mc.main(["--mkcert", "--out", str(tmp_path / "c1")]) == 2               # no root CA yet, --install-ca not given
    assert "mkcert -install" in capsys.readouterr().err
    monkeypatch.setenv("FAKE_FAIL", "1")
    assert mc.main(["--mkcert", "--install-ca", "--out", str(tmp_path / "c2")]) == 2
    assert "mkcert failed: boom" in capsys.readouterr().err


# ==================================================================================================== run_server: pure helpers
def test_certificate_pairs_are_found_and_the_newest_wins(rs, tmp_path):
    assert rs.find_certificate_pair(tmp_path / "nowhere") is None
    assert rs.find_certificate_pair(tmp_path) is None
    (tmp_path / "lonely-key.pem").write_text("k")                                 # a key without its certificate
    (tmp_path / "orphan.pem").write_text("c")                                     # a certificate without its key
    assert rs.find_certificate_pair(tmp_path) is None
    for name, age in (("old", 3000), ("new", 10), ("middle", 1000)):
        cert, key = tmp_path / f"{name}.pem", tmp_path / f"{name}-key.pem"
        cert.write_text("c")
        key.write_text("k")
        stamp = datetime.now().timestamp() - age
        os.utime(cert, (stamp, stamp))
    cert, key = rs.find_certificate_pair(tmp_path)
    assert (cert.name, key.name) == ("new.pem", "new-key.pem")


@pytest.mark.parametrize("pattern, host, expected", [
    ("pc.local", "PC.local", True), ("pc.local", "other.local", False), ("192.168.1.5", "192.168.1.5", True),
    ("*.example.com", "www.example.com", True), ("*.example.com", "example.com", False), ("*.example.com", "evil.com", False)])
def test_certificate_name_matching(rs, pattern, host, expected):
    assert rs._name_matches(pattern, host) is expected


def test_port_check(rs):
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        assert rs.port_problem("127.0.0.1", port)                                 # the operating system's message
    assert rs.port_problem("127.0.0.1", port) is None


def test_websocket_library_detection(rs, monkeypatch):
    def installed(*names):
        return types.SimpleNamespace(util=types.SimpleNamespace(find_spec=lambda name, *a: object() if name in names else None))

    monkeypatch.setattr(rs, "importlib", installed())
    assert rs.websocket_library() is None
    monkeypatch.setattr(rs, "importlib", installed("wsproto"))
    assert rs.websocket_library() == "wsproto"
    monkeypatch.setattr(rs, "importlib", installed("wsproto", "websockets"))
    assert rs.websocket_library() == "websockets"


# ==================================================================================================== run_server: certificate inspection
def write_pair(directory: Path, name: str, cert, key) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.pem").write_bytes(cert_pem(cert))
    (directory / f"{name}-key.pem").write_bytes(key_pem(key))


@pytest.fixture()
def authority(mc):
    return mc.create_ca()


def inspect(rs, directory: Path, name: str, phone_hosts: list[str]):
    tls = rs.Tls(directory / f"{name}.pem", directory / f"{name}-key.pem")
    rs.inspect_certificate(tls, phone_hosts)
    return tls


def test_inspect_a_good_certificate(rs, mc, authority, tmp_path):
    leaf, key = mc.issue_leaf(*authority, ["192.168.1.50", "127.0.0.1"], ["localhost", "pc.local"])
    write_pair(tmp_path, "good", leaf, key)
    tls = inspect(rs, tmp_path, "good", ["192.168.1.50", "pc.local"])
    assert tls.warnings == []
    assert any(n.startswith("valid until") for n in tls.notes) and any("covers" in n and "192.168.1.50" in n for n in tls.notes)


def test_inspect_flags_every_way_a_phone_would_refuse_the_certificate(rs, mc, authority, tmp_path):
    ca, ca_key = authority
    now = datetime.now(timezone.utc)
    cases = {
        "expired": (mc.issue_leaf(ca, ca_key, ["192.168.1.50"], [], days=30, now=now - timedelta(days=400)), "EXPIRED"),
        "soon": (mc.issue_leaf(ca, ca_key, ["192.168.1.50"], [], days=6), "expires on"),
    }
    for name, (pair, expected) in cases.items():
        write_pair(tmp_path, name, *pair)
        warnings = inspect(rs, tmp_path, name, ["192.168.1.50"]).warnings
        assert len(warnings) == 1 and expected in warnings[0] and "make_cert.py" in warnings[0], (name, warnings)
    write_pair(tmp_path, "moved", *mc.issue_leaf(ca, ca_key, ["192.168.1.50"], ["localhost"]))      # the PC has a new address
    warnings = inspect(rs, tmp_path, "moved", ["192.168.1.77"]).warnings
    assert len(warnings) == 1 and "NOT valid for 192.168.1.77" in warnings[0]


def test_inspect_flags_a_certificate_without_san_and_an_unreadable_one(rs, mc, authority, tmp_path):
    ca, ca_key = authority
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    no_san = (x509.CertificateBuilder().subject_name(ca.subject).issuer_name(ca.subject).public_key(key.public_key())
              .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
              .not_valid_after(now + timedelta(days=90)).sign(ca_key, hashes.SHA256()))
    write_pair(tmp_path, "nosan", no_san, key)
    warnings = inspect(rs, tmp_path, "nosan", ["192.168.1.50"]).warnings
    assert any("no Subject Alternative Name" in w for w in warnings)
    (tmp_path / "junk.pem").write_text("not a certificate", encoding="utf-8")
    (tmp_path / "junk-key.pem").write_text("x", encoding="utf-8")
    assert "cannot read the certificate junk.pem" in inspect(rs, tmp_path, "junk", []).warnings[0]


def test_resolve_tls_rules(rs, mc, tmp_path, server_env, monkeypatch):
    import argparse
    leaf, key = mc.issue_leaf(*mc.create_ca(), ["127.0.0.1"], ["localhost"])
    write_pair(tmp_path / "certs", "facescan", leaf, key)

    def args(**kw):
        base = dict(no_tls=False, cert=None, key=None, certs_dir=str(tmp_path / "certs"))
        return argparse.Namespace(**{**base, **kw})

    assert rs.resolve_tls(args(no_tls=True)) is None                              # --no-tls wins over everything
    assert rs.resolve_tls(args()).cert.name == "facescan.pem"                     # discovered
    assert rs.resolve_tls(args(certs_dir=str(tmp_path / "empty"))) is None
    chosen = rs.resolve_tls(args(cert=str(tmp_path / "certs" / "facescan.pem"), key=str(tmp_path / "certs" / "facescan-key.pem")))
    assert chosen.key.name == "facescan-key.pem"
    with pytest.raises(SystemExit, match="must be given together"):
        rs.resolve_tls(args(cert=str(tmp_path / "certs" / "facescan.pem")))
    with pytest.raises(SystemExit, match="file not found"):
        rs.resolve_tls(args(cert=str(tmp_path / "nope.pem"), key=str(tmp_path / "nope-key.pem")))
    monkeypatch.setenv("FACESCAN_CERT", str(tmp_path / "certs" / "facescan.pem"))
    monkeypatch.setenv("FACESCAN_KEY", str(tmp_path / "certs" / "facescan-key.pem"))
    assert rs.resolve_tls(args(certs_dir=str(tmp_path / "empty"))).cert.name == "facescan.pem"       # environment variables


# ==================================================================================================== run_server: --check and the banner
@pytest.fixture()
def lan(monkeypatch):
    monkeypatch.setattr("app.api.common.lan_ips", lambda: ["192.168.1.50", "10.0.0.7"])


def check(rs, capsys, tmp_path, *extra, skip_ws_check=True, dist="built"):
    """Run `run_server.py --check`; the dashboard folder is a temporary one so the result does not depend on frontend/dist."""
    if dist == "built":
        (tmp_path / "dist").mkdir(exist_ok=True)
        (tmp_path / "dist" / "index.html").write_text("<!doctype html>", encoding="utf-8")
    os.environ["FACESCAN_FRONTEND_DIST"] = str(tmp_path / "dist")                # undone by the server_env fixture
    argv = ["--check", "--host", "127.0.0.1", "--port", "8765", "--data-dir", str(tmp_path / "data"), *extra]
    if skip_ws_check:
        argv.append("--no-ws-check")
    code = rs.main(argv)
    return code, capsys.readouterr().out


def test_check_prints_the_addresses_the_demo_engine_and_the_http_warning(rs, tmp_path, server_env, lan, capsys):
    code, out = check(rs, capsys, tmp_path, "--provider", "synthetic", "--no-tls")
    assert code == 0
    assert "http://localhost:8765/" in out and "http://192.168.1.50:8765/mobile" in out and "10.0.0.7" in out
    assert "SYNTHETIC DEMO" in out and "no real face is scanned" in out
    assert "HTTP only" in out and "make_cert.py" in out                           # the phone cannot use the camera over HTTP
    key = (tmp_path / "data" / "admin_key").read_text(encoding="utf-8").strip()
    assert len(key) >= 16 and key in out


def test_hide_key_keeps_the_key_off_the_screen(rs, tmp_path, server_env, lan, capsys):
    code, out = check(rs, capsys, tmp_path, "--provider", "synthetic", "--no-tls", "--hide-key")
    key = (tmp_path / "data" / "admin_key").read_text(encoding="utf-8").strip()
    assert code == 0 and key and key not in out and "(hidden)" in out


def test_key_from_the_environment_is_used_and_not_written(rs, tmp_path, server_env, lan, capsys, monkeypatch):
    monkeypatch.setenv("FACESCAN_ADMIN_KEY", "k" * 24)
    code, out = check(rs, capsys, tmp_path, "--provider", "synthetic", "--no-tls")
    assert code == 0 and "k" * 24 in out and "(FACESCAN_ADMIN_KEY)" in out
    assert not (tmp_path / "data" / "admin_key").exists()


def test_check_with_a_certificate_shows_https_urls(rs, mc, tmp_path, server_env, lan, capsys):
    mc.make_builtin(tmp_path / "certs", tmp_path / "ca", ["192.168.1.50", "127.0.0.1"], ["localhost"])
    code, out = check(rs, capsys, tmp_path, "--provider", "synthetic", "--certs-dir", str(tmp_path / "certs"))
    assert code == 0
    assert "https://localhost:8765/" in out and "https://192.168.1.50:8765/mobile" in out
    assert "valid until" in out and "covers" in out and "[!]" not in out.split("WebSocket library")[1]


def test_check_warns_when_the_pcs_address_is_not_in_the_certificate(rs, mc, tmp_path, server_env, monkeypatch, capsys):
    monkeypatch.setattr("app.api.common.lan_ips", lambda: ["192.168.1.99"])      # DHCP gave the PC a new address
    mc.make_builtin(tmp_path / "certs", tmp_path / "ca", ["192.168.1.50"], ["localhost"])
    code, out = check(rs, capsys, tmp_path, "--provider", "synthetic", "--certs-dir", str(tmp_path / "certs"))
    assert code == 0 and "NOT valid for 192.168.1.99" in out and "make_cert.py" in out


def test_public_host_option_and_ipv6_brackets(rs, tmp_path, server_env, lan, capsys):
    code, out = check(rs, capsys, tmp_path, "--provider", "synthetic", "--no-tls", "--public-host", "fd00::1")
    assert code == 0 and "http://[fd00::1]:8765/mobile" in out
    code, out = check(rs, capsys, tmp_path, "--provider", "synthetic", "--no-tls", "--public-host", "pc.local")
    assert "http://pc.local:8765/mobile" in out


def test_missing_model_is_a_warning_not_a_crash(rs, tmp_path, server_env, lan, capsys):
    code, out = check(rs, capsys, tmp_path, "--provider", "mediapipe", "--no-tls", "--model", str(tmp_path / "none.task"))
    assert code == 0 and "model file missing" in out and "download_model.py" in out and "MISSING" in out


def test_unbuilt_dashboard_is_a_warning_with_the_fix(rs, tmp_path, server_env, lan, capsys):
    code, out = check(rs, capsys, tmp_path, "--provider", "synthetic", "--no-tls", dist="missing")
    assert code == 0 and "the dashboard is not built" in out and "npm run build" in out


def test_missing_websocket_library_is_a_problem(rs, tmp_path, server_env, lan, capsys, monkeypatch):
    monkeypatch.setattr(rs, "websocket_library", lambda: None)
    code, out = check(rs, capsys, tmp_path, "--provider", "synthetic", "--no-tls", skip_ws_check=False)
    assert code == 2 and "[x] no WebSocket library" in out and "requirements.txt" in out
    monkeypatch.setattr(rs, "websocket_library", lambda: "websockets")
    code, out = check(rs, capsys, tmp_path, "--provider", "synthetic", "--no-tls", skip_ws_check=False)
    assert code == 0 and "websockets" in out and "[x]" not in out


def test_busy_port_is_reported_and_nothing_is_started(rs, tmp_path, server_env, lan, capsys):
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        code = rs.main(["--host", "127.0.0.1", "--port", str(port), "--data-dir", str(tmp_path / "data"),
                        "--provider", "synthetic", "--no-tls", "--no-ws-check"])
    out = capsys.readouterr().out
    assert code == 2 and f"port {port} cannot be used" in out and f"--port {port + 1}" in out


def test_invalid_threshold_file_is_reported(rs, tmp_path, server_env, capsys, monkeypatch):
    bad = tmp_path / "thresholds.json"
    bad.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("FACESCAN_THRESHOLDS_JSON", str(bad))
    code = rs.main(["--check", "--no-ws-check", "--no-tls", "--provider", "synthetic", "--data-dir", str(tmp_path / "data")])
    assert code == 2 and "invalid configuration" in capsys.readouterr().err


# ==================================================================================================== download_model
def make_bundle(path: Path, size: int = 600_000, member: str = "face_landmarker.tflite") -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:
        z.writestr(member, os.urandom(size))
    return path


@pytest.fixture()
def no_proxy(monkeypatch):
    for name in [k for k in os.environ if k.lower().endswith("_proxy")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(urllib.request, "_opener", None)                          # urllib caches its proxy settings
    yield
    urllib.request._opener = None


@pytest.fixture()
def web(tmp_path, no_proxy):
    """A local HTTP server: /good.task (a bundle), /page.html (an error page), anything else 404."""
    root = tmp_path / "www"
    root.mkdir()
    make_bundle(root / "good.task")
    (root / "page.html").write_text("<html>blocked by the proxy</html>", encoding="utf-8")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(root), **k)

        def log_message(self, *a):                                                 # keep the test output clean
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_official_model_url(dm):
    assert dm.MODEL_URL.startswith("https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/")
    assert dm.MODEL_URL.endswith("/face_landmarker.task")


def test_check_bundle(dm, tmp_path):
    dm.check_bundle(make_bundle(tmp_path / "good.task"))
    with pytest.raises(dm.DownloadError, match="unexpected file size"):
        dm.check_bundle(make_bundle(tmp_path / "tiny.task", size=100))
    big_text = tmp_path / "big.task"
    big_text.write_bytes(b"<html>" + b"x" * 700_000)
    with pytest.raises(dm.DownloadError, match="not a .task bundle"):
        dm.check_bundle(big_text)
    with pytest.raises(dm.DownloadError, match="no .tflite"):
        dm.check_bundle(make_bundle(tmp_path / "other.task", member="readme.txt"))


def install(dm, dest, **kw):
    options = dict(url=None, file=None, force=False, expected_sha256=None, verify_load=False, quiet=True)
    options.update(kw)
    return dm.install(dest, **options)


def test_install_from_a_local_file_and_the_force_flag(dm, tmp_path):
    first, second = make_bundle(tmp_path / "a.task"), make_bundle(tmp_path / "b.task")
    dest = tmp_path / "models" / "face_landmarker.task"
    assert install(dm, dest, file=first) == dest and dest.read_bytes() == first.read_bytes()
    assert install(dm, dest, file=second) == dest and dest.read_bytes() == first.read_bytes()          # installed: kept
    install(dm, dest, file=second, force=True)
    assert dest.read_bytes() == second.read_bytes()
    assert [p.name for p in dest.parent.iterdir()] == ["face_landmarker.task"]                         # no .part left behind


def test_install_refuses_bad_input_and_leaves_nothing_behind(dm, tmp_path):
    good = make_bundle(tmp_path / "good.task")
    dest = tmp_path / "models" / "m.task"
    with pytest.raises(dm.DownloadError, match="file not found"):
        install(dm, dest, file=tmp_path / "missing.task")
    page = tmp_path / "saved-page.task"
    page.write_text("<html>Access denied</html>", encoding="utf-8")
    with pytest.raises(dm.DownloadError, match="unexpected file size"):
        install(dm, dest, file=page)
    with pytest.raises(dm.DownloadError, match="sha256 mismatch"):
        install(dm, dest, file=good, expected_sha256="0" * 64)
    assert not dest.exists() and list(dest.parent.iterdir()) == []
    digest = dm.sha256_of(good)
    assert install(dm, dest, file=good, expected_sha256=digest.upper()) == dest                         # case-insensitive
    broken = tmp_path / "models" / "broken.task"
    broken.write_bytes(b"x")
    with pytest.raises(dm.DownloadError):
        install(dm, broken, file=good)                                                                  # an installed file is checked too


def test_install_over_http_and_file_urls_and_every_failure_mode(dm, tmp_path, web):
    assert install(dm, tmp_path / "m1" / "x.task", url=f"{web}/good.task").is_file()
    assert install(dm, tmp_path / "m2" / "x.task", url=(tmp_path / "www" / "good.task").as_uri()).is_file()
    with pytest.raises(dm.DownloadError, match="HTTP 404"):
        install(dm, tmp_path / "m3" / "x.task", url=f"{web}/missing.task")
    with pytest.raises(dm.DownloadError, match="unexpected file size"):                                 # a proxy's error page
        install(dm, tmp_path / "m4" / "x.task", url=f"{web}/page.html")
    with pytest.raises(dm.DownloadError, match="cannot download"):
        install(dm, tmp_path / "m5" / "x.task", url="http://127.0.0.1:9/x.task")
    for folder in ("m3", "m4", "m5"):
        assert list((tmp_path / folder).iterdir()) == []


def test_load_check_finds_a_damaged_model(dm, tmp_path):
    pytest.importorskip("mediapipe")
    fake = make_bundle(tmp_path / "fake.task")                                     # a ZIP with random bytes as the .tflite
    with pytest.raises(dm.DownloadError, match="could not be loaded"):
        dm.load_check(fake, quiet=True)
    dest = tmp_path / "models" / "m.task"
    with pytest.raises(dm.DownloadError, match="could not be loaded"):
        install(dm, dest, file=fake, verify_load=True)


def test_download_model_command_line_exit_codes(dm, tmp_path, web, capsys):
    dest = str(tmp_path / "models" / "m.task")
    good = make_bundle(tmp_path / "good.task")
    assert dm.main(["--dest", dest, "--file", str(good), "--no-load-test"]) == 0
    assert "Installed" in capsys.readouterr().out
    assert dm.main(["--dest", dest, "--file", str(good), "--no-load-test"]) == 0                       # second run: nothing to do
    assert "Already installed" in capsys.readouterr().out
    assert dm.main(["--dest", str(tmp_path / "m2.task"), "--file", str(tmp_path / "nope.task")]) == 1
    assert "file not found" in capsys.readouterr().err
    assert dm.main(["--dest", str(tmp_path / "m3.task"), "--file", str(good), "--sha256", "f" * 64, "--no-load-test"]) == 1
    assert "sha256 mismatch" in capsys.readouterr().err
    assert dm.main(["--dest", str(tmp_path / "m4.task"), "--url", "http://127.0.0.1:9/x.task", "--no-load-test"]) == 1
    err = capsys.readouterr().err
    assert "cannot download" in err and "--file" in err and dm.MODEL_URL in err                      # tells how to get it by hand
    assert dm.main(["--dest", str(tmp_path / "m5.task"), "--url", f"{web}/good.task", "--no-load-test"]) == 0


# ==================================================================================================== run_server: "which address do I open?"
# The first real start on Windows: the console said `Uvicorn running on https://0.0.0.0:8000`, the person typed that into the
# browser (0.0.0.0 is where the server LISTENS - Windows browsers cannot open it, and a bare address has no https:// either)
# and start.bat never opened a browser. These tests pin the fix: one clear address, printed only when it works.
def test_ready_box_names_the_one_address_to_open(rs):
    text = rs.ready_text("https://localhost:8000/", https=True, key_line="Dashboard key: abc123")
    assert "https://localhost:8000/" in text and "Dashboard key: abc123" in text
    assert "Do NOT type 0.0.0.0" in text                                          # the address people copy from uvicorn
    assert "'https://'" in text and "Your connection is not private" in text and "trust-certificate.bat" in text
    assert text.isascii()                                                         # legacy Windows consoles
    plain = rs.ready_text("http://localhost:8000/", https=False, key_line=None)
    assert "http://localhost:8000/" in plain and "Do NOT type 0.0.0.0" in plain
    assert "Your connection is not private" not in plain and "Dashboard key" not in plain


def test_the_misleading_listen_address_line_is_filtered(rs):
    def record(message, *args):
        return logging.LogRecord("uvicorn.error", logging.INFO, __file__, 1, message, args, None)

    hide = rs.HideListenAddress()
    assert hide.filter(record("Uvicorn running on %s://%s:%d (Press CTRL+C to quit)", "https", "0.0.0.0", 8000)) is False
    assert hide.filter(record("Application startup complete.")) is True
    assert hide.filter(record("Started server process [%d]", 42)) is True


def test_announce_waits_until_the_server_listens_then_opens_the_browser(rs, monkeypatch, capsys):
    opened: list[str] = []
    monkeypatch.setattr(rs, "open_in_browser", lambda url: opened.append(url) or True)
    server = types.SimpleNamespace(started=False, should_exit=False)
    result: list[bool] = []
    worker = threading.Thread(target=lambda: result.append(rs.announce_when_started(
        server, "THE-READY-BOX", "https://localhost:8000/", open_browser=True, poll=0.01)))
    worker.start()
    time.sleep(0.2)                                    # the engine is still loading: the port is closed, so nothing may happen yet
    assert opened == [] and capsys.readouterr().out == "" and worker.is_alive()
    server.started = True
    worker.join(10)
    assert result == [True] and opened == ["https://localhost:8000/"]
    assert "THE-READY-BOX" in capsys.readouterr().out


def test_announce_without_open_prints_only_and_reports_a_missing_browser(rs, monkeypatch, capsys):
    opened: list[str] = []
    monkeypatch.setattr(rs, "open_in_browser", lambda url: opened.append(url) or False)
    server = types.SimpleNamespace(started=True, should_exit=False)
    assert rs.announce_when_started(server, "BOX", "https://localhost:8000/", open_browser=False, poll=0.01) is True
    assert opened == [] and "BOX" in capsys.readouterr().out                       # --open was not given: no browser
    assert rs.announce_when_started(server, "BOX", "https://localhost:8000/", open_browser=True, poll=0.01) is True
    assert opened == ["https://localhost:8000/"] and "open the address above by hand" in capsys.readouterr().out


def test_announce_gives_up_quietly_when_the_server_never_starts(rs, monkeypatch, capsys):
    opened: list[str] = []
    monkeypatch.setattr(rs, "open_in_browser", lambda url: opened.append(url) or True)
    failed = types.SimpleNamespace(started=False, should_exit=True)               # start-up failed: uvicorn asks to exit
    assert rs.announce_when_started(failed, "BOX", "u", open_browser=True, poll=0.01) is False
    stuck = types.SimpleNamespace(started=False, should_exit=False)
    assert rs.announce_when_started(stuck, "BOX", "u", open_browser=True, timeout=0.05, poll=0.01) is False
    assert opened == [] and capsys.readouterr().out == ""


def test_open_in_browser_never_starts_a_text_browser_inside_the_terminal(rs, monkeypatch):
    called: list[str] = []
    monkeypatch.setattr(rs.webbrowser, "open", lambda url: called.append(url) or True)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert rs.open_in_browser("https://localhost:8000/") is False and called == []   # no desktop
    monkeypatch.setenv("DISPLAY", ":0")
    assert rs.open_in_browser("https://localhost:8000/") is True and called == ["https://localhost:8000/"]

    def boom(url):
        raise RuntimeError("no browser installed")

    monkeypatch.setattr(rs.webbrowser, "open", boom)
    assert rs.open_in_browser("https://localhost:8000/") is False                    # a browser problem is never fatal


def test_a_real_start_prints_ready_only_when_listening_and_never_advertises_0_0_0_0(tmp_path):
    """Start the real script and look at what a person sees and what answers."""
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>dashboard-page</title>", encoding="utf-8")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith("FACESCAN_") and k not in ("DISPLAY", "WAYLAND_DISPLAY")}
    env.update(FACESCAN_FRONTEND_DIST=str(dist), PYTHONUNBUFFERED="1")              # never open a real browser from a test
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPTS / "run_server.py"), "--provider", "synthetic", "--no-tls", "--no-ws-check",
         "--open", "--host", "127.0.0.1", "--port", str(port), "--data-dir", str(tmp_path / "data")],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
    lines: list[str] = []
    ready = threading.Event()

    def pump():
        for line in proc.stdout:
            lines.append(line)
            if "READY - open this address" in line:
                ready.set()

    threading.Thread(target=pump, daemon=True).start()
    try:
        assert ready.wait(90), "".join(lines)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))       # the READY box promises this address works
        with opener.open(f"http://localhost:{port}/", timeout=15) as response:
            assert response.status == 200 and b"dashboard-page" in response.read()
    finally:
        proc.terminate()
        proc.wait(30)
    output = "".join(lines)
    assert f"http://localhost:{port}/" in output and "Do NOT type 0.0.0.0" in output
    assert "Uvicorn running on" not in output and "0.0.0.0:" not in output          # the line that sent people to a dead address
    assert "open the address above by hand" in output                               # no desktop here: told, not hijacked


def test_start_scripts_open_the_dashboard_and_keep_the_window_readable():
    bat = (ROOT / "start.bat").read_bytes()
    trust = (ROOT / "trust-certificate.bat").read_bytes()
    for name, data in (("start.bat", bat), ("trust-certificate.bat", trust)):
        assert data.isascii(), name                                                 # cmd.exe reads them in the OEM code page
        assert b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b""), f"{name} must use CRLF line endings"
    assert b"run_server.py --open %*" in bat                                        # the browser opens by itself
    assert bat.count(b"pause") >= 2 and b":fail" in bat                             # errors stay on screen, not a flash
    assert b"trust-certificate.bat" in bat and b".trust-asked" in bat               # asked once, never nagged
    assert b"certutil -user -addstore" in trust and b"choice" in trust              # current user only, and only on a yes
    assert b"%errorlevel% neq 0" in trust                                           # certutil returns negative HRESULTs
    assert "--open" in (ROOT / "start.sh").read_text(encoding="utf-8")
