"""Minimal base58 (Bitcoin alphabet) and ed25519 point check. Standard library only."""
import os

ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_INDEX = {c: i for i, c in enumerate(ALPHABET)}


def b58encode(data: bytes) -> str:
    n = int.from_bytes(data, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = ALPHABET[r] + out
    pad = len(data) - len(data.lstrip(b"\0"))
    return "1" * pad + out


def b58decode(s: str) -> bytes:
    n = 0
    for ch in s:
        if ch not in _INDEX:
            raise ValueError("invalid base58 character")
        n = n * 58 + _INDEX[ch]
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(s) - len(s.lstrip("1"))
    return b"\0" * pad + body


def is_valid_pubkey(s: str) -> bool:
    try:
        return len(b58decode(s)) == 32
    except ValueError:
        return False


# --- ed25519 curve membership (so generated references look like real public keys) ---
_P = 2**255 - 19
_D = (-121665 * pow(121666, _P - 2, _P)) % _P


def is_on_curve(pub: bytes) -> bool:
    """True if the 32 bytes decompress to a valid ed25519 point."""
    if len(pub) != 32:
        return False
    y = int.from_bytes(pub, "little") & ((1 << 255) - 1)
    if y >= _P:
        return False
    u = (y * y - 1) % _P
    v = (_D * y * y + 1) % _P
    x2 = u * pow(v, _P - 2, _P) % _P
    if x2 == 0:
        return (pub[31] >> 7) == 0
    return pow(x2, (_P - 1) // 2, _P) == 1


def random_pubkey() -> str:
    """A random valid ed25519 public key. No private key exists or is ever known."""
    while True:
        raw = os.urandom(32)
        if is_on_curve(raw):
            return b58encode(raw)
