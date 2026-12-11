"""The vault's encryption: round trips, and every way a value must refuse to open."""

from uuid import uuid4

import pytest

from app.vault.crypto import (
    MasterKey,
    VaultError,
    new_data_key,
    new_master_key_text,
    open_item,
    rewrap_user_key,
    seal_item,
    unwrap_user_key,
    wrap_user_key,
)
from scripts.vault_key import read_value, set_value


def master() -> MasterKey:
    return MasterKey.from_text(new_master_key_text())


def test_a_sealed_item_opens_for_its_user_item_and_kind() -> None:
    key, item = new_data_key(), uuid4()
    sealed = seal_item(key, 7, item, "site_login", b"hunter2")
    assert open_item(key, 7, item, "site_login", sealed) == b"hunter2"
    assert b"hunter2" not in sealed


def test_two_seals_of_one_value_differ() -> None:
    key, item = new_data_key(), uuid4()
    assert seal_item(key, 7, item, "otp", b"123456") != seal_item(key, 7, item, "otp", b"123456")


@pytest.mark.parametrize(
    "change",
    ["user", "item", "kind", "key", "byte", "nonce", "short"],
)
def test_a_changed_owner_item_kind_key_or_byte_does_not_open(change: str) -> None:
    key, item = new_data_key(), uuid4()
    sealed = seal_item(key, 7, item, "site_login", b"hunter2")
    user, kind = 7, "site_login"
    if change == "user":
        user = 8
    elif change == "item":
        item = uuid4()
    elif change == "kind":
        kind = "google_token"
    elif change == "key":
        key = new_data_key()
    elif change == "byte":
        sealed = sealed[:-1] + bytes([sealed[-1] ^ 1])
    elif change == "nonce":
        sealed = bytes([sealed[0] ^ 1]) + sealed[1:]
    elif change == "short":
        sealed = sealed[:10]
    with pytest.raises(VaultError):
        open_item(key, user, item, kind, sealed)  # type: ignore[arg-type]


def test_a_user_key_unwraps_only_with_its_master_and_user() -> None:
    m, data = master(), new_data_key()
    wrapped = wrap_user_key(m, 7, data)
    assert unwrap_user_key(m, 7, wrapped) == data
    with pytest.raises(VaultError):
        unwrap_user_key(master(), 7, wrapped)
    with pytest.raises(VaultError):
        unwrap_user_key(m, 8, wrapped)


def test_rotation_keeps_the_data_key_and_the_old_master_no_longer_opens_it() -> None:
    old, new, data = master(), master(), new_data_key()
    rewrapped = rewrap_user_key(old, new, 7, wrap_user_key(old, 7, data))
    assert unwrap_user_key(new, 7, rewrapped) == data
    with pytest.raises(VaultError):
        unwrap_user_key(old, 7, rewrapped)


def test_master_keys_have_stable_distinct_ids_and_never_show_the_key() -> None:
    text = new_master_key_text()
    a, b = MasterKey.from_text(text), MasterKey.from_text(text)
    assert a.id == b.id and len(a.id) == 8
    assert master().id != a.id
    assert text not in repr(a) and a.key.hex() not in repr(a)


@pytest.mark.parametrize("bad", ["", "not base64!", "c2hvcnQ="])
def test_a_bad_master_key_is_refused(bad: str) -> None:
    with pytest.raises(ValueError):
        MasterKey.from_text(bad)


def test_the_env_editor_sets_replaces_and_removes_one_line() -> None:
    text = "A=1\nVAULT_MASTER_KEY=old\nB=2\n"
    assert read_value(text, "VAULT_MASTER_KEY") == "old"
    replaced = set_value(text, "VAULT_MASTER_KEY", "new")
    assert replaced == "A=1\nVAULT_MASTER_KEY=new\nB=2\n"
    assert set_value(replaced, "VAULT_MASTER_KEY_OLD", "x").endswith("VAULT_MASTER_KEY_OLD=x\n")
    assert set_value(replaced, "VAULT_MASTER_KEY", None) == "A=1\nB=2\n"
