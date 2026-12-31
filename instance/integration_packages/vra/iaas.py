from instance.integration_packages.vra.base_url import vra_base_url as _vra_base_url
from instance.src.tools.logger import log
from instance.src.tools.tools import invoke_apiV3


class VraApiError(Exception):
    def __init__(self, step: str, status_code: int):
        self.step = step
        self.status_code = status_code
        super().__init__(f"{step} : HTTP {status_code}")


@log
def vraRenewToken(user_name,password,server) -> str:
    base_url = _vra_base_url(server)
    uri = f'{base_url}/csp/gateway/am/api/login?access_token'
    headers ={'Content-Type':'application/json'}
    body = {'username':user_name,
            'password':password}
    result = invoke_apiV3('POST',uri,headers,body, timeout=(5, 15))
    if not result.ok or result.status_code >=300:
        raise VraApiError("Authentification vRA", result.status_code)
    return result.json()['refresh_token']

@log
def vraGenerateBearerToken(serverfqdn,token) -> str:
    base_url = _vra_base_url(serverfqdn)
    uri = f'{base_url}/iaas/api/login'
    headers ={'Content-Type':'application/json'}
    body = {'refreshToken':token}
    result = invoke_apiV3('POST',uri,headers,body, timeout=(5, 15))
    if not result.ok or result.status_code >=300:
        raise VraApiError("Obtention du jeton vRA", result.status_code)
    return result.json()['token']

@log
def vraGetOrgId(serverfqdn,bearerToken) -> str:
    base_url = _vra_base_url(serverfqdn)
    uri = f"{base_url}/csp/gateway/am/api/loggedin/user/orgs"
    headers ={'csp-auth-token':bearerToken}
    result = invoke_apiV3('GET',uri,headers, timeout=(5, 15))
    if not result.ok or result.status_code >=300:
        raise VraApiError("Lecture du tenant vRA", result.status_code)
    data = result.json()
    if not isinstance(data, dict):
        raise ValueError("Réponse du tenant vRA invalide.")
    if "results" in data:
        results = data["results"]
        org_id = results[0].get("id") if (
            isinstance(results, list) and results and isinstance(results[0], dict)
        ) else None
    else:
        links = data.get("refLinks")
        org_id = links[0].rstrip("/").split("/")[-1] if (
            isinstance(links, list) and links and isinstance(links[0], str)
        ) else None
    if not isinstance(org_id, str) or not org_id.strip():
        raise ValueError("Identifiant du tenant vRA absent de la réponse.")
    return org_id.strip()
