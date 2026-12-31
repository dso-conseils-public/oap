from fastapi_sqlalchemy import db
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from instance.src.tools.tools import APIErrors
from instance.src.tools.logger import log


@log
def db_request_table(req: str, params: dict[str, str] | None = None, db_session=None):
    """This function handles database queries using SQLAlchemy.

    Keyword arguments:
    req -- the SQL query to be executed, provided as a string.

    params -- a dictionary of parameters to be passed to the SQL query. The keys in the dictionary represent named
    placeholders in the SQL query, while the corresponding values are the actual data to be substituted in those placeholders.
    For example, if your SQL query is 'SELECT * FROM users WHERE id = :user_id', you would pass {'user_id': 123} as the params
    dictionary. This allows for safer and more dynamic query execution by avoiding SQL injection risks. The default value for
    this parameter is None, which means no parameters are passed to the query (default None)

    db_session -- An optional SQLAlchemy session object. If not provided, the default session from `db.session` is used (default None)

    Return a list of dictionaries containing the query results. In case of errors, returns a dictionary with error details or raises an APIErrors exception.
    """
    if not db_session:
        db_session = db.session
    try:
        request = text(req)
        query_result = db_session.execute(request, params).all()

    # case sql_alchemy error
    except SQLAlchemyError as err:
        return {
            "request": req,
            "status": "error",
            "detail": {"pg error code": err.code, "message": str(err._sql_message)},
        }

    # case undetermined error
    except Exception as err:
        details = {"message": str(err)}
        return APIErrors(status_code=500, detail=details)

    result = [v._asdict() for v in query_result]

    return result
