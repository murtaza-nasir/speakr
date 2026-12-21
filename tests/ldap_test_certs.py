"""Write a CA and a server certificate for the LDAP test server.

    python tests/ldap_test_certs.py <directory> [host name ...]

The osixia/openldap image creates its certificate from a CA inside the image
that expired in January 2026, so the TLS tests of
tests/test_ldap_real_server.py bring their own: ca.crt, ldap.crt and
ldap.key, valid for 30 days, for the host names given (default
ldap.example.org). The files are copied into the container before its first
start; see the head of tests/test_ldap_real_server.py. LDAP_TEST_CA_FILE is
the ca.crt written here.
"""
import datetime
import os
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def _name(common_name):
    return x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Speakr tests"),
                      x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def _write(path, data, mode):
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "wb") as stream:
        stream.write(data)


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 1
    directory, hosts = argv[1], argv[2:] or ["ldap.example.org"]
    os.makedirs(directory, exist_ok=True)
    now = datetime.datetime.now(datetime.timezone.utc)
    start, end = now - datetime.timedelta(minutes=5), now + datetime.timedelta(days=30)

    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca = (x509.CertificateBuilder().subject_name(_name("Speakr LDAP test CA")).issuer_name(_name("Speakr LDAP test CA"))
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(start).not_valid_after(end)
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                       content_commitment=False, key_encipherment=False,
                                       data_encipherment=False, key_agreement=False,
                                       encipher_only=False, decipher_only=False), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
          .sign(ca_key, hashes.SHA256()))

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    certificate = (x509.CertificateBuilder().subject_name(_name(hosts[0])).issuer_name(ca.subject)
                   .public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(start).not_valid_after(end)
                   .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                   .add_extension(x509.SubjectAlternativeName([x509.DNSName(host) for host in hosts]), critical=False)
                   .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                   .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
                   .sign(ca_key, hashes.SHA256()))

    _write(os.path.join(directory, "ca.crt"), ca.public_bytes(serialization.Encoding.PEM), 0o644)
    _write(os.path.join(directory, "ldap.crt"), certificate.public_bytes(serialization.Encoding.PEM), 0o644)
    _write(os.path.join(directory, "ldap.key"), key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()), 0o600)
    print(f"Wrote ca.crt, ldap.crt and ldap.key for {', '.join(hosts)} to {directory}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
