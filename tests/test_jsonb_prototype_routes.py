from instance.core.mock_route_policy import is_mock_credential_request


def test_vra_integration_routes_are_allowed_for_the_local_mock(monkeypatch):
    monkeypatch.setenv("OAP_JSONB_MOCK_SCHEDULERS", "true")

    assert is_mock_credential_request("GET", "/cred/integrations/vra")
    assert is_mock_credential_request("POST", "/cred/integrations/vra")
    assert is_mock_credential_request("POST", "/cred/integrations/vra/test")
    assert not is_mock_credential_request("POST", "/cred/integrations/unknown/test")
    assert is_mock_credential_request("PUT", "/cred/integrations/vra/vraAccount_local_OAP")
    assert is_mock_credential_request("DELETE", "/cred/integrations/vra/vraAccount_local_OAP")


def test_vra_integration_routes_remain_blocked_without_mock_scheduler(monkeypatch):
    monkeypatch.delenv("OAP_JSONB_MOCK_SCHEDULERS", raising=False)

    assert not is_mock_credential_request("GET", "/cred/integrations/vra")
    assert not is_mock_credential_request("POST", "/cred/integrations/vra")
