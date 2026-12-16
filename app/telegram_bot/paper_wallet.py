"""Paper wallet keys and QR codes, generated in memory (nothing is written to disk)."""
import hashlib
from io import BytesIO

import qrcode
from Crypto.Hash import RIPEMD160, keccak
from ecdsa import SECP256k1, SigningKey
from qrcode.image.styledpil import StyledPilImage

B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def base58check(payload: bytes) -> str:
    data = payload + hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    n = int.from_bytes(data, "big")
    encoded = ""
    while n:
        n, r = divmod(n, 58)
        encoded = B58_ALPHABET[r] + encoded
    return "1" * (len(data) - len(data.lstrip(b"\0"))) + encoded


def btc_wallet(key: SigningKey | None = None) -> tuple[str, str]:
    """(private key in WIF, P2PKH address), both for the uncompressed public key."""
    key = key or SigningKey.generate(curve=SECP256k1)  # os.urandom based
    public = b"\x04" + key.get_verifying_key().to_string()
    h160 = RIPEMD160.new(hashlib.sha256(public).digest()).digest()
    return base58check(b"\x80" + key.to_string()), base58check(b"\x00" + h160)


def checksum_encode(address: str) -> str:
    """EIP-55 mixed-case checksum of a hex address."""
    address = address.lower().replace("0x", "")
    digest = keccak.new(digest_bits=256, data=address.encode("ascii")).hexdigest()
    return "0x" + "".join(c.upper() if int(digest[i], 16) >= 8 else c for i, c in enumerate(address))


def eth_wallet(key: SigningKey | None = None) -> tuple[str, str]:
    """(private key in hex, checksummed address)."""
    key = key or SigningKey.generate(curve=SECP256k1)
    digest = keccak.new(digest_bits=256, data=key.get_verifying_key().to_string()).hexdigest()
    return key.to_string().hex(), checksum_encode(digest[24:])


def qr_png(data: str) -> bytes:
    qr = qrcode.QRCode(version=4, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4)
    qr.add_data(data)
    buffer = BytesIO()
    qr.make_image(image_factory=StyledPilImage).save(buffer)
    return buffer.getvalue()
