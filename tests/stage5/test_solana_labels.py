"""Real-data Solana account-type label derivation (chain state + stored fee-payer evidence)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine

from bip.config import load_settings
from bip.db.engine import create_db_engine
from bip.db.repository import Repository
from bip.ml.labels import LabelStore
from bip.ml.solana_labels import (
    SOURCE,
    SOURCE_SIGNED,
    SYSTEM_PROGRAM,
    classify_account,
    derive_labels,
)
from bip.providers.registry import SOLANA_READ_METHODS, default_registry

TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    e = create_db_engine(load_settings(data_root=tmp_path / "data", env="test"))
    yield e
    e.dispose()


def test_classify_account_rules() -> None:
    assert classify_account(
        {"exists": True, "owner": SYSTEM_PROGRAM, "executable": False, "space": 0}, fee_payer=False
    ) == ("wallet_account", "system_owned")
    assert classify_account(
        {"exists": True, "owner": TOKEN, "executable": False, "space": 165}, fee_payer=False
    ) == ("token_account", "token_program_owned")
    assert classify_account(
        {
            "exists": True,
            "owner": "BPFLoaderUpgradeab1e11111111111111111111111",
            "executable": True,
            "space": 36,
        },
        fee_payer=False,
    ) == ("solana_program", "executable")
    # mints and unknown program-owned accounts are never guessed
    assert (
        classify_account(
            {"exists": True, "owner": TOKEN, "executable": False, "space": 82}, fee_payer=False
        )
        is None
    )
    # closed accounts: only labelled when stored evidence shows the account signed (paid fees)
    assert classify_account({"exists": False}, fee_payer=True) == (
        "wallet_account",
        "closed_fee_payer",
    )
    assert classify_account({"exists": False}, fee_payer=False) is None
    assert classify_account(None, fee_payer=False) is None


def test_registry_allows_readonly_account_reads() -> None:
    assert {"getAccountInfo", "getMultipleAccounts"} <= SOLANA_READ_METHODS
    reg = default_registry()
    for pid in (
        "solana-public",
        "helius-sol",
        "alchemy-sol",
        "validationcloud-sol",
        "publicnode-sol",
    ):
        assert "getMultipleAccounts" in reg.get(pid).methods


def test_derive_labels_dry_run_and_idempotent_apply(engine) -> None:  # type: ignore[no-untyped-def]
    repo = Repository(engine)
    a_wallet = "14ASfgLP3HoRmxEdhh1yAsnWTwCycyRUPMPAYEMnKfGG"
    a_token = "1KqUNDtmzDUkiT6F6iZUdPjYAuaKWKh5rPpwTFTxguT"
    a_mint = "1bxEZLQyLm4iVWaYxjQV3HjNMgme9eQYX75CfeqAkw8"
    states = {
        a_wallet: {
            "exists": True,
            "owner": SYSTEM_PROGRAM,
            "executable": False,
            "space": 0,
            "slot": 1,
            "provider": "helius-sol",
        },
        a_token: {
            "exists": True,
            "owner": TOKEN,
            "executable": False,
            "space": 165,
            "slot": 1,
            "provider": "helius-sol",
        },
        a_mint: {
            "exists": True,
            "owner": TOKEN,
            "executable": False,
            "space": 82,
            "slot": 1,
            "provider": "helius-sol",
        },
    }
    dry = derive_labels(repo, states, apply=False)
    assert dry["applied"] is False
    assert dry["basis"] == {"system_owned": 1, "token_program_owned": 1, "unlabelled": 1}
    assert LabelStore(repo).training_rows("solana", "real") == []

    first = derive_labels(repo, states, apply=True)
    assert first["write"]["added"] == 6  # 2 labelled accounts x 3 account-type labels
    rows = LabelStore(repo).training_rows("solana", "real")
    got = {(r["address"], r["label"]): bool(r["value"]) for r in rows}
    assert got[(a_wallet, "wallet_account")] is True
    assert got[(a_wallet, "token_account")] is False
    assert got[(a_token, "token_account")] is True
    assert got[(a_token, "wallet_account")] is False
    assert not any(addr == a_mint for addr, _ in got)
    assert {r["source"] for r in rows} <= {SOURCE, SOURCE_SIGNED}
    assert all(r["status"] == "verified" for r in rows)

    again = derive_labels(repo, states, apply=True)
    assert again["unchanged_rows"] == 6
    assert "write" not in again
    assert len(LabelStore(repo).training_rows("solana", "real")) == 6
