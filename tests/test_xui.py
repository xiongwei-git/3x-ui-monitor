from app.xui import XUIClient, canonical_ip, parse_client_connections, parse_clients, parse_snapshot


def test_cluster_snapshot_uses_one_master_response_and_discards_node_tokens():
    snapshot = parse_snapshot(
        source_name="Primary Panel",
        is_cluster=True,
        status={
            "cpu": 12.5,
            "mem": {"current": 25, "total": 100},
            "disk": {"current": 20, "total": 100},
            "xray": {"state": "running", "version": "26.7.11"},
        },
        nodes=[
            {
                "id": 7,
                "guid": "node-guid",
                "name": "US-01",
                "status": "online",
                "xrayState": "running",
                "apiToken": "must-not-survive",
            }
        ],
        client_pages=[
            {
                "items": [
                    {
                        "email": "primary",
                        "enable": True,
                        "traffic": {"up": 10, "down": 20},
                    }
                ],
                "summary": {"online": ["primary"]},
            }
        ],
        ips_by_guid={
            "node-guid": {
                "primary": [
                    {"ip": "1.1.1.1", "timestamp": 1_700_000_000},
                    {"ip": "1.1.1.1", "timestamp": 1_700_000_010},
                ]
            }
        },
        now=1_700_000_100,
        ip_window_seconds=1800,
    )

    assert [node.name for node in snapshot.nodes] == ["Primary Panel", "US-01"]
    assert all(not hasattr(node, "api_token") for node in snapshot.nodes)
    assert snapshot.clients[0].ip_count == 1
    assert snapshot.clients[0].traffic_total == 30


def test_ipv6_privacy_addresses_are_grouped_by_64_prefix():
    assert canonical_ip("2001:db8:1:2::1") == "2001:db8:1:2::/64"
    assert canonical_ip("2001:db8:1:2::ffff") == "2001:db8:1:2::/64"


def test_connection_parser_preserves_full_ip_and_node_attribution():
    connections = parse_client_connections(
        {
            "node-guid": {
                "primary": [
                    {"ip": "2001:db8:1:2::1234", "timestamp": 1_700_000_095},
                    {"ip": "::ffff:203.0.113.9", "timestamp": 1_700_000_000},
                    {"ip": "not-an-ip", "timestamp": 1_700_000_099},
                ]
            }
        },
        now=1_700_000_100,
        ip_window_seconds=1800,
        active_seconds=30,
    )

    assert [(item.node_key, item.email, item.ip_address) for item in connections] == [
        ("node-guid", "primary", "2001:db8:1:2::1234"),
        ("node-guid", "primary", "203.0.113.9"),
    ]
    assert connections[0].active is True
    assert connections[1].active is False


def test_online_clients_are_unioned_across_paged_summary():
    clients = parse_clients(
        client_pages=[
            {
                "summary": {"online": ["unused", "America-2"]},
                "items": [
                    {"email": "America-2", "enable": True, "traffic": {"up": 10, "down": 20, "lastOnline": 123}},
                    {"email": "America-3", "enable": True, "traffic": {"up": 30, "down": 40}},
                ],
            },
            {
                "summary": {"online": ["super"]},
                "items": [{"email": "super", "enable": True, "traffic": {"up": 50, "down": 60}}],
            },
        ],
        ips_by_guid={},
        now=200,
        ip_window_seconds=1800,
    )

    by_email = {client.email: client for client in clients}
    assert by_email["America-2"].online is True
    assert by_email["super"].online is True
    assert by_email["America-3"].online is False
    assert by_email["America-2"].last_online == 123


def test_presence_fetch_combines_online_clients_with_attributed_full_ips(monkeypatch):
    client = XUIClient("https://panel.example.com/custom", "token")
    monkeypatch.setattr(
        client,
        "_fetch_client_pages",
        lambda: [{"summary": {"online": ["primary"]}, "items": [{"email": "primary", "traffic": {}}]}],
    )
    monkeypatch.setattr(
        client,
        "_request",
        lambda method, path: {
            "node-guid": {"primary": [{"ip": "203.0.113.9", "timestamp": 1_700_000_099}]}
        },
    )

    presence = client.fetch_presence(now=1_700_000_100, ip_window_seconds=1800, active_seconds=30)

    assert presence.clients[0].online is True
    assert presence.clients[0].ip_count == 1
    assert presence.connections[0].node_key == "node-guid"
    assert presence.connections[0].ip_address == "203.0.113.9"
    assert presence.connections[0].active is True
