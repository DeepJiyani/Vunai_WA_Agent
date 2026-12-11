"""The vault's encryption (Phase 7): AES-256-GCM, a master key, one data key per user.

- The master key (32 bytes, base64 in ``VAULT_MASTER_KEY``) is never in the database.
  Its ID, a hash of the key, is: a wrapped user key names the master key that opens it.
- Each user's data key is random and stored only wrapped by the master key, with the user
  bound into the associated data. Deleting the wrapped key makes the user's items unreadable.
- Each item is sealed with the user's data key, a fresh nonce, and associated data that
  binds it to its user, item ID and kind: a sealed value copied to another user or item
  does not open.

Every sealed value is ``nonce (12 bytes) || ciphertext || tag (16 bytes)``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
from dataclasses import dataclass
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_BYTES = 32
NONCE_BYTES = 12
TAG_BYTES = 16
MASTER_ID_BYTES = 8


class VaultError(Exception):
    """A value does not open: wrong key, wrong owner, or changed bytes. Never says which."""


@dataclass(frozen=True)
class MasterKey:
    """A master key and its ID (the first 8 bytes of a hash of the key)."""

    key: bytes

    def __post_init__(self) -> None:
        if len(self.key) != KEY_BYTES:
            raise ValueError("a master key has 32 bytes")

    @property
    def id(self) -> bytes:
        return hashlib.sha256(b"wa-agent vault master id|" + self.key).digest()[:MASTER_ID_BYTES]

    @classmethod
    def from_text(cls, text: str) -> MasterKey:
        """Read a master key from its base64 form in .env."""
        try:
            key = base64.b64decode(text.strip(), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("the master key is not valid base64") from exc
        return cls(key)

    def __repr__(self) -> str:  # never show the key, also not in a traceback
        return f"MasterKey(id={self.id.hex()})"


def new_master_key_text() -> str:
    """A new random master key in the base64 form .env keeps."""
    return base64.b64encode(os.urandom(KEY_BYTES)).decode("ascii")


def new_data_key() -> bytes:
    return os.urandom(KEY_BYTES)


def _seal(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(NONCE_BYTES)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def _open(key: bytes, sealed: bytes, aad: bytes) -> bytes:
    if len(sealed) < NONCE_BYTES + TAG_BYTES:
        raise VaultError("cannot open")
    try:
        return AESGCM(key).decrypt(sealed[:NONCE_BYTES], sealed[NONCE_BYTES:], aad)
    except InvalidTag as exc:
        raise VaultError("cannot open") from exc


def _user_key_aad(user_id: int, master: MasterKey) -> bytes:
    return b"user_key|" + str(user_id).encode() + b"|" + master.id


def _item_aad(user_id: int, item_id: UUID, kind: str) -> bytes:
    return f"item|{user_id}|{item_id}|{kind}".encode()


def wrap_user_key(master: MasterKey, user_id: int, data_key: bytes) -> bytes:
    if len(data_key) != KEY_BYTES:
        raise ValueError("a data key has 32 bytes")
    return _seal(master.key, data_key, _user_key_aad(user_id, master))


def unwrap_user_key(master: MasterKey, user_id: int, wrapped: bytes) -> bytes:
    return _open(master.key, wrapped, _user_key_aad(user_id, master))


def seal_item(data_key: bytes, user_id: int, item_id: UUID, kind: str, value: bytes) -> bytes:
    return _seal(data_key, value, _item_aad(user_id, item_id, kind))


def open_item(data_key: bytes, user_id: int, item_id: UUID, kind: str, sealed: bytes) -> bytes:
    return _open(data_key, sealed, _item_aad(user_id, item_id, kind))


def rewrap_user_key(old: MasterKey, new: MasterKey, user_id: int, wrapped: bytes) -> bytes:
    """Key rotation: the same data key, wrapped under the new master key."""
    return wrap_user_key(new, user_id, unwrap_user_key(old, user_id, wrapped))
