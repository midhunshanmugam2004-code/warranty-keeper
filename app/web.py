from pathlib import Path

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import Request
from fastapi.responses import Response
from fastapi.templating import Jinja2Templates

from app.db import get_db
from app.security import (
    get_or_create_csrf_token,
    get_session_data,
    set_csrf_cookie,
)

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def get_current_user(request: Request) -> dict | None:
    session = get_session_data(request)
    if not session:
        return None
    uid, sv = session
    try:
        oid = ObjectId(uid)
    except InvalidId:
        return None
    user = get_db().users.find_one({"_id": oid, "is_verified": True})
    if not user:
        return None
    if int(user.get("session_version", 0)) != sv:
        return None
    return user


def render(
    request: Request,
    template_name: str,
    context: dict | None = None,
    status_code: int = 200,
) -> Response:
    csrf_token, is_new = get_or_create_csrf_token(request)
    payload = {
        "request": request,
        "csrf_token": csrf_token,
        "current_user": get_current_user(request),
    }
    if context:
        payload.update(context)
    response = templates.TemplateResponse(request, template_name, payload, status_code=status_code)
    if is_new:
        set_csrf_cookie(response, csrf_token)
    return response
