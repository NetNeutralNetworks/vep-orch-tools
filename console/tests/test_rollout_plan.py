"""The order and the batches of a rollout, and what the pre-check rules out."""
from types import SimpleNamespace

from app import actions, rollouts


def device(name, role="standalone", reachable=True, cluster=None):
    return SimpleNamespace(name=name, cluster_role=role, reachable=reachable, removed_at=None,
                           cluster_name=cluster, ncubed_version="20250723-0002")


def test_batches_are_1_5_30_then_30():
    devices = [device(f"d{i:03}") for i in range(70)]
    batches = [batch for _, batch, _ in rollouts.plan(devices, "reboot", {})]
    assert [batches.count(n) for n in (1, 2, 3, 4)] == [1, 5, 30, 30]
    assert batches.count(5) == 4


def test_secondaries_first_primaries_last():
    devices = [device("a", "primary"), device("b", "secondary"), device("c")]
    names = [d.name for d, _, _ in rollouts.plan(devices, "reboot", {})]
    assert names == ["b", "c", "a"]


def test_unreachable_is_skipped_and_takes_no_place_in_a_batch():
    devices = [device("a", reachable=False), device("b"), device("c")]
    planned = {d.name: (batch, reason) for d, batch, reason in
               rollouts.plan(devices, "reboot", {})}
    assert planned["a"][0] == 0 and "Unreachable" in planned["a"][1]
    assert planned["b"] == (1, None) and planned["c"] == (2, None)


def test_not_batched_runs_everything_at_once():
    devices = [device(f"d{i}") for i in range(8)]
    assert {b for _, b, _ in rollouts.plan(devices, "reboot", {}, batched=False)} == {1}


def test_upgradeable_follows_lowest_previous_version():
    target = {"version": "20260129-0000", "lowest_previous_version": "20231003-0003"}
    assert actions.upgradeable("20231003-0003", target)
    assert actions.upgradeable("20250723-0002", target)
    assert not actions.upgradeable("20231003-0002", target)
    assert not actions.upgradeable(None, target)


def test_members_of_one_cluster_never_share_a_batch():
    devices = [device("a1", "primary", cluster="a"), device("a2", "secondary", cluster="a"),
               device("b1", "primary", cluster="b"), device("b2", "secondary", cluster="b")]
    planned = rollouts.plan(devices, "reboot", {})
    batch_of = {d.name: batch for d, batch, _ in planned}
    assert batch_of["a1"] != batch_of["a2"] and batch_of["b1"] != batch_of["b2"]
    assert [d.name for d, _, _ in planned] == ["a2", "b2", "a1", "b1"]
