import logging
import functools
import os
from logging.handlers import RotatingFileHandler
import time
from pathlib import Path

ROOT_PATH = Path(__file__).resolve().parent.parent.parent.parent


def _log_file(name: str) -> Path:
    # OAP_LOG_DIR is relative to the OAP root unless absolute (local runs: .local/logs).
    path = ROOT_PATH / (os.environ.get("OAP_LOG_DIR") or "logs") / name
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def log(func):
    logger = get_api_logger()

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        log_prefix = f"[{func.__code__.co_filename} {func.__name__} ln: {func.__code__.co_firstlineno}]"
        start_time = time.time()
        logger.info(f"{log_prefix} function started")
        try:
            result = func(*args, **kwargs)
            end_time = time.time()
            duration = end_time - start_time
            for key in ["password", "token", "bearerToken"]:
                if key in kwargs:
                    kwargs.pop(key, None)
            logger.debug(f"{log_prefix} {args} {kwargs}")
            logger.info(f"{log_prefix} function executed in {duration:.4f} seconds")
            return result
        except Exception as e:
            logger.exception(f"{log_prefix} exception: {str(e)}")
            raise e

    return wrapper


def get_sched_logger():
    # Set up a specific logger for apsheduler
    apsched_log = logging.getLogger("apscheduler")
    apsched_log.setLevel(logging.INFO)

    # Add the log message handler to the logger
    apsched_handler = (
        logging.StreamHandler() if os.environ.get("OAP_LOG_STDOUT") == "true"
        else RotatingFileHandler(_log_file("apscheduler.log"), maxBytes=100000, backupCount=10)
    )
    apsched_handler.setFormatter(
        logging.Formatter(
            "[%(asctime)s] %(levelname)s [%(name)s.%(funcName)s:%(lineno)d] %(message)s"
        )
    )
    if not apsched_log.hasHandlers():
        apsched_log.addHandler(apsched_handler)
    apsched_log.propagate = False
    return apsched_log


def get_api_logger():
    # Set up a specific logger for the api
    api_log = logging.getLogger("api")
    api_log.setLevel(logging.INFO)

    # Add the log message handler to the logger
    api_handler = (
        logging.StreamHandler() if os.environ.get("OAP_LOG_STDOUT") == "true"
        else RotatingFileHandler(_log_file("instance.log"), maxBytes=100000, backupCount=10)
    )
    api_handler.setFormatter(
        logging.Formatter("[%(asctime)s] %(levelname)s %(message)s")
    )
    if not api_log.hasHandlers():
        api_log.addHandler(api_handler)
    api_log.propagate = False
    return api_log
