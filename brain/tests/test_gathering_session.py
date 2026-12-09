from dofus_brain.world.farming_stats import observe_gathering_session


def test_gathering_session_counts_new_receipts_and_xp_once_across_reconnect():
    job = {}
    payload = {
        "character": {"entity_id": 42}, "flow": {"client_port": 9000},
        "jobs": [{"job_id": 24, "xp": 100}],
        "profession_events": [{"kind": "gather", "offset": 1, "item_id": 312, "quantity": 3}],
    }

    def observe():
        return observe_gathering_session(job, payload, lambda _: "Fer", lambda _: "Mineur")

    assert observe()
    payload["jobs"][0]["xp"] = 110
    payload["profession_events"].append({"kind": "gather", "offset": 2, "item_id": 312, "quantity": 5})
    assert observe()
    assert not observe()
    payload["flow"]["client_port"] = 9001
    payload["profession_events"] = []
    assert observe()
    assert job["stats"]["nodes_harvested"] == 1
    assert job["stats"]["harvested_resources"]["312"] == {"name": "Fer", "quantity": 5, "nodes": 1}
    assert job["stats"]["profession_xp"]["24"] == {"name": "Mineur", "xp": 10}
