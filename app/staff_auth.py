from os import environ
from secrets import compare_digest
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import HTTPBasic, HTTPBasicCredentials

staff_login = HTTPBasic(realm="Yeniseher staff")


def require_staff(credentials: Annotated[HTTPBasicCredentials, Depends(staff_login)]):
    username = environ.get("STAFF_USERNAME", "")
    password = environ.get("STAFF_PASSWORD", "")
    valid_user = compare_digest(credentials.username.encode(), username.encode())
    valid_password = compare_digest(credentials.password.encode(), password.encode())
    if not (username and password and valid_user and valid_password):
        raise HTTPException(
            status_code=401, detail="Əməkdaş girişi tələb olunur.",
            headers={"WWW-Authenticate": 'Basic realm="Yeniseher staff"', "Cache-Control": "no-store"},
        )
