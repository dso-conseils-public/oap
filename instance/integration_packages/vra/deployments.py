import concurrent.futures
import threading
import time
from instance.integration_packages.vra.base_url import vra_base_url as _vra_base_url

from instance.src.tools.logger import log, get_api_logger
from instance.src.tools.tools import invoke_apiV3



def invoke_request_by_threading(
    uri: str,
    my_result: list,
    headers: dict,
    errors: list,
    lock: threading.Lock,
    max_retries: int = 3,
):
    logger = get_api_logger()

    last_error: str | None = None
    for attempt in range(max_retries):
        try:
            result = invoke_apiV3(method="GET", uri=uri, headers=headers)
        except Exception as exc:
            last_error = f"exception: {type(exc).__name__}: {exc}"
            time.sleep(0.5 * (2**attempt))
            continue

        if not result.ok or result.status_code >= 300:
            last_error = f"http: {result.status_code} {result.reason} body={result.text[:200]!r}"
            time.sleep(0.5 * (2**attempt))
            continue

        try:
            payload = result.json()
        except Exception as exc:
            last_error = f"json: {type(exc).__name__}: {exc} body={result.text[:200]!r}"
            time.sleep(0.5 * (2**attempt))
            continue

        content = payload.get("content") if isinstance(payload, dict) else None
        if not isinstance(content, list):
            last_error = "payload 'content' is not a list"
            time.sleep(0.5 * (2**attempt))
            continue

        with lock:
            my_result.extend(content)
        return

    with lock:
        errors.append({"uri": uri, "error": last_error or "unknown"})
    logger.error(f"vRA page fetch failed after retries: {uri} ({last_error})")

@log
def vraGetAllDeployments(serverfqdn:str,bearerToken:str,lastUpdatedAt:str|None=None, deleted=False) -> list:

    # params
    returnedList =[]
    indexPage = 0

    if deleted == True:
        deleted_param = '&deleted=True'
    else:
        deleted_param = ''

    expand ='&expand=blueprint&expand=lastRequest&expand=project&expand=resources&expand=inprogressRequests'
    if lastUpdatedAt:
        # date_filter = f"&$filter=(lastUpdatedAt gt '{lastUpdatedAt}')"
        date_filter = f"&lastUpdatedAt=[{lastUpdatedAt},]"
    else:
        date_filter = ""
    base_url = _vra_base_url(serverfqdn)
    templateUri = f"{base_url}/deployment/api/deployments?page={indexPage}&size=200{expand}{deleted_param}{date_filter}"

    uri = templateUri
    headers ={'Content-Type' : 'application/json','Authorization': f'Bearer {bearerToken}'}

    # request number of results
    result = invoke_apiV3('GET',uri,headers)
    if not result.ok or result.status_code >=300:
        raise Exception((result.status_code,result.reason))
    totalPages = result.json()['totalPages']
    if not isinstance(totalPages, int) or isinstance(totalPages, bool) or totalPages < 0:
        raise ValueError("Invalid vRA deployments page count")

    errors: list = []
    lock = threading.Lock()

    # request all occurences
    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
        for indexPage in range(totalPages):
            uri = f"{base_url}/deployment/api/deployments?page={indexPage}&size=200{expand}{deleted_param}{date_filter}"
            executor.submit(
                invoke_request_by_threading, uri, returnedList, headers, errors, lock
            )

    if errors:
        raise Exception(f"vRA deployments pagination errors={len(errors)} example={errors[0]}")

    return returnedList

@log
def vraGetAllResources(serverfqdn:str,bearerToken:str,createdAt:str|None=None) -> list:

    # params
    returnedList =[]
    indexPage = 0

    expand ='&expand=project&expand=deployment&expand=currentRequest&expand=inprogressRequests'

    if createdAt:
        # date_filter = f"&$filter=(createdAt gt '{createdAt}')"
        date_filter = f"&createdAt=[{createdAt},]"
    else:
        date_filter = ""

    base_url = _vra_base_url(serverfqdn)
    templateUri = f'{base_url}/deployment/api/resources?page={indexPage}&size=200{expand}{date_filter}'

    uri = templateUri
    headers ={'Content-Type' : 'application/json','Authorization': f'Bearer {bearerToken}'}

    # request number of results
    result = invoke_apiV3('GET',uri,headers)
    if not result.ok or result.status_code >=300:
        raise Exception((result.status_code,result.reason))
    totalPages = result.json()['totalPages']
    if not isinstance(totalPages, int) or isinstance(totalPages, bool) or totalPages < 0:
        raise ValueError("Invalid vRA resources page count")

    errors: list = []
    lock = threading.Lock()

    # request all occurences
    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
        for indexPage in range(totalPages):
            uri = f"{base_url}/deployment/api/resources?page={indexPage}&size=200{expand}{date_filter}"
            executor.submit(
                invoke_request_by_threading, uri, returnedList, headers, errors, lock
            )

    if errors:
        raise Exception(f"vRA resources pagination errors={len(errors)} example={errors[0]}")

    return returnedList
