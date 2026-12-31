import json
import requests
import urllib3
from requests.auth import HTTPBasicAuth
from pydantic import BaseModel
from time import perf_counter

from instance.core.api_call_stats import record_api_call
from instance.core.runtime_mode import check_mock_request, is_mock_mode


class APIErrors(BaseModel):
    status_code: int
    detail: dict


class APIException(Exception):
    pass


def invoke_apiV3(
    method,
    uri,
    headers,
    body: dict | None = None,
    auth: HTTPBasicAuth | None = None,
    proxies: dict | None = None,
    jsonbody: dict | None = None,
    timeout: float | tuple[float, float] | None = None,
):
    """invoke a request API.

    Every call is counted per endpoint in ``api_call_stats`` (no payload nor credential).

    Parameters:
        method(str): the methode for the request ['GET','POST','PATCH','PUT']
        uri(str): the url of the API request
        headers(dict): headers for the request
        auth: HTTPBasicAuth if None authentification must be passed with headers
        body (dict): body to pass to the request

    Returns:
        result (requests.models.Response): returned answer from requests
    """
    started = perf_counter()
    status = None
    size = 0
    try:
        result = _send_apiV3(method, uri, headers, body, auth, proxies, jsonbody, timeout)
        status, size = result.status_code, len(result.content or b"")
        return result
    finally:
        record_api_call(method, uri, status, round((perf_counter() - started) * 1000), size)


def _send_apiV3(method, uri, headers, body, auth, proxies, jsonbody, timeout):
    check_mock_request(uri)
    urllib3.disable_warnings(category=urllib3.exceptions.InsecureRequestWarning)
    payload = json.dumps(body) if body else None
    allow_redirects = not is_mock_mode()

    match method:
        case "GET":
            result = requests.get(
                url=uri,
                headers=headers,
                verify=False,
                auth=auth,
                proxies=proxies,
                data=payload,
                json=jsonbody,
                allow_redirects=allow_redirects,
                timeout=timeout,
            )
        case "POST":
            result = requests.post(
                url=uri,
                headers=headers,
                verify=False,
                auth=auth,
                proxies=proxies,
                data=payload,
                json=jsonbody,
                allow_redirects=allow_redirects,
                timeout=timeout,
            )
        case "PUT":
            result = requests.put(
                url=uri,
                headers=headers,
                verify=False,
                auth=auth,
                proxies=proxies,
                data=payload,
                json=jsonbody,
                allow_redirects=allow_redirects,
                timeout=timeout,
            )
        case "PATCH":
            result = requests.patch(
                url=uri,
                headers=headers,
                verify=False,
                auth=auth,
                proxies=proxies,
                data=payload,
                json=jsonbody,
                allow_redirects=allow_redirects,
                timeout=timeout,
            )
    return result
