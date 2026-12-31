import asyncio

from instance.src.routers import root


def test_home_redirects_to_deployments():
    response = asyncio.run(root.index())
    assert response.status_code == 302
    assert response.headers["location"] == "/app/"
