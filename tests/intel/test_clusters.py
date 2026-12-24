"""Clustering and movement rules on a hand-verifiable synthetic ledger (no network, no database).

Ledger (Ethereum-shaped addresses):

* F funds W1, W2, W3 first           -> one probable cluster {F, W1, W2, W3} (shared_funder)
* X funds 60 wallets (incl. U1, U2)  -> X is a hub; U1 and U2 must stay unlinked
* A1, A2 pay deposit D1; B1 pays D2;
  D1 and D2 forward to H             -> A1, A2 linked (deposit_reuse, strong); D*, H not members
* S1, S2 sweep token T to C          -> cluster {C, S1, S2} (common_sweep)
* M1 <-> M2 three times each way     -> weak link, never merged
* U3, U4 both pay router R           -> nothing (R is a known contract)
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from bip.intel import clusters as cl
from bip.intel import movements as mv
from bip.intel.clusters import Params, Xfer

ETH = 10**18
T0 = datetime(2026, 11, 1, tzinfo=UTC)


def addr(name: str) -> str:
    return "0x" + name.encode().hex().ljust(40, "0")[:40]


F, X, D1, D2, H, C, R, T, WETH = (
    addr(n) for n in ("F", "X", "D1", "D2", "H", "C", "R", "T", "WETH")
)
W1, W2, W3, U1, U2, U3, U4 = (addr(n) for n in ("W1", "W2", "W3", "U1", "U2", "U3", "U4"))
A1, A2, B1, S1, S2, M1, M2, Q = (addr(n) for n in ("A1", "A2", "B1", "S1", "S2", "M1", "M2", "Q"))

_n = 0


def xf(
    sender: str,
    recipient: str,
    amount: int | None = ETH,
    *,
    asset: str | None = None,
    block: int = 100,
    tx: str | None = None,
    classification: str = "unclassified",
) -> Xfer:
    global _n
    _n += 1
    return Xfer(
        tx_id=tx or f"0xtx{_n:04d}",
        position=block,
        time=T0 + timedelta(seconds=12 * block),
        asset=asset,
        sender=sender,
        recipient=recipient,
        amount=amount,
        decimals=None if asset else 18,
        classification=classification,
    )


def ledger() -> list[Xfer]:
    rows = [xf(F, w, block=10) for w in (W1, W2, W3)]
    rows += [xf(X, addr(f"x{i}"), block=20) for i in range(58)] + [xf(X, U1), xf(X, U2)]
    rows += [
        xf(A1, D1, block=200),
        xf(A2, D1, 2 * ETH, block=210),
        xf(D1, H, ETH - 10**15, block=205),
        xf(D1, H, 2 * ETH - 10**15, block=220),
        xf(B1, D2, block=300),
        xf(D2, H, ETH - 10**15, block=301),
    ]
    rows += [
        xf(S1, C, 500, asset=T, block=400),
        xf(S1, C, 50, asset=T, block=402),
        xf(S2, C, 700, asset=T, block=401),
        xf(S2, C, 70, asset=T, block=403),
    ]
    rows += [xf(M1, M2, block=500 + i) for i in range(3)] + [
        xf(M2, M1, block=510 + i) for i in range(3)
    ]
    rows += [xf(U3, R, block=600), xf(U4, R, block=601)]
    return rows


def build(level: cl.Level = "probable", params: Params | None = None) -> cl.Result:
    return cl.build("ethereum", ledger(), [R], level=level, params=params)


def members(result: cl.Result) -> list[set[str]]:
    return [set(c.members) for c in result.clusters]


def test_the_golden_ledger_clusters_exactly_as_expected() -> None:
    result = build()
    assert sorted(members(result), key=len, reverse=True) == [
        {F, W1, W2, W3},
        {C, S1, S2},
        {A1, A2},
    ]
    assert X in result.excluded
    assert result.deposits.hub_of == {D1: H, D2: H}
    everyone: set[str] = set[str]().union(*members(result))
    assert not everyone & {X, U1, U2, U3, U4, R, D1, D2, H, B1, M1, M2}


def test_a_deposit_reuse_link_is_strong_and_cites_both_payments_and_the_forward() -> None:
    result = build()
    link = next(k for k in result.links if k.rule == "deposit_reuse")
    assert (link.strength, {link.a, link.b}) == ("strong", {A1, A2})
    assert link.detail == {"deposit_address": D1, "hub": H}
    assert len(link.evidence) >= 3
    cluster = next(c for c in result.clusters if A1 in c.members)
    assert cluster.basis == "statistical_signal"
    funder_cluster = next(c for c in result.clusters if F in c.members)
    assert funder_cluster.basis == "hypothesis"
    assert funder_cluster.rules == {"shared_funder": 3}


def test_strong_level_merges_only_strong_links() -> None:
    assert members(build("strong")) == [{A1, A2}]


def test_weak_links_are_reported_but_never_merged() -> None:
    result = build()
    weak = [k for k in result.links if k.strength == "weak"]
    assert [(k.rule, {k.a, k.b}) for k in weak] == [("mutual_transfers", {M1, M2})]


def test_cluster_ids_are_deterministic_and_order_independent() -> None:
    a = build()
    b = cl.build("ethereum", list(reversed(ledger())), [R])
    assert [c.id for c in a.clusters] == [c.id for c in b.clusters]
    assert all(c.id.startswith("c:ethereum:") for c in a.clusters)


def test_a_merge_past_the_size_cap_is_refused_and_reported() -> None:
    result = build(params=Params(max_cluster_size=3))
    assert {F, W1, W2, W3} not in members(result)
    assert result.refused
    assert "size limit" in result.refused[0]["note"]


def test_a_single_payment_is_not_a_sweep() -> None:
    """With sparse data, one stored payment is trivially "100% of outflow"; that is not a sweep."""
    rows = [xf(addr(f"p{i}"), C, ETH, block=900 + i) for i in range(3)]
    assert cl.build("ethereum", rows, []).clusters == []


def test_a_funder_of_too_many_wallets_links_nobody() -> None:
    rows = [xf(F, addr(f"f{i}"), block=10) for i in range(25)]
    assert cl.build("ethereum", rows, []).clusters == []


def test_movement_classes() -> None:
    rows = [
        *ledger(),
        xf(Q, R, ETH, asset=WETH, tx="0xswapbuy", block=700),
        xf(R, Q, 1000, asset=T, tx="0xswapbuy", block=700),
        xf(Q, R, 400, asset=T, tx="0xswapsell", block=701),
        xf(R, Q, ETH, asset=WETH, tx="0xswapsell", block=701),
        xf("0x" + "0" * 40, Q, 5, asset=T, classification="mint", block=702),
    ]
    result = cl.build("ethereum", rows, [R])
    classes = mv.classify(
        rows,
        deposits=result.deposits,
        cluster_of=result.cluster_of(),
        excluded=result.excluded,
        base_assets=[WETH],
    )
    by = {(x.sender, x.recipient, x.tx_id): c for x, (c, _b) in zip(rows, classes, strict=True)}
    assert by[(A1, D1, rows[63].tx_id)] == "cex_deposit"
    assert classes[66][0] == "internal_move"  # D1 -> H forward
    assert classes[0][0] == "internal_move"  # F -> W1, same cluster
    assert by[(M1, M2, rows[73].tx_id)] == "transfer"
    assert by[(Q, R, "0xswapbuy")] == by[(R, Q, "0xswapbuy")] == "swap_buy"
    assert by[(Q, R, "0xswapsell")] == by[(R, Q, "0xswapsell")] == "swap_sell"
    assert classes[-1] == ("mint", "observed")
    assert by[(U3, R, rows[-7].tx_id)] == "unknown"  # to a contract, not a swap


def test_flows_between_groups_add_up_and_keep_missing_amounts_missing() -> None:
    # small payments next to bigger ones elsewhere, so they are not a sweep into C
    rows = [
        *ledger(),
        xf(W1, X, 10 * ETH, block=799),
        xf(W2, X, 10 * ETH, block=799),
        xf(W1, C, None, block=800),
        xf(W2, C, 3 * ETH, block=801),
    ]
    result = cl.build("ethereum", rows, [R])
    classes = mv.classify(
        rows,
        deposits=result.deposits,
        cluster_of=result.cluster_of(),
        excluded=result.excluded,
        base_assets=[],
    )
    out = mv.flows(rows, classes, result.cluster_of(), native_decimals=18)
    funder_id = next(c.id for c in result.clusters if F in c.members)
    sweep_id = next(c.id for c in result.clusters if C in c.members)
    inter = next(f for f in out["items"] if f["source"] == funder_id and f["target"] == sweep_id)
    assert (inter["count"], inter["missing_amounts"]) == (2, 1)
    assert inter["amount_raw"] == str(3 * ETH)
    assert inter["amount"] == "3"
    intra = next(f for f in out["items"] if f["source"] == funder_id and f["target"] == funder_id)
    assert intra["intra_cluster"] is True
    assert intra["classes"] == {"internal_move": 3}
    assert sum(out["class_totals"].values()) == len(rows)
