"""Accesso con password: stato, login, logout, impostazione e rimozione della password."""

from typing import Annotated

from fastapi import APIRouter, Cookie, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from app.api.deps import SessionDep
from app.security import auth

router = APIRouter(prefix="/auth", tags=["auth"])

SessionCookie = Annotated[str | None, Cookie(alias=auth.COOKIE)]


class AuthStatusOut(BaseModel):
    enabled: bool
    authenticated: bool


class LoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class PasswordIn(BaseModel):
    new_password: str = Field(min_length=8, max_length=200)
    current_password: str | None = Field(default=None, max_length=200)


class DisableIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)


def _set_cookie(response: Response, request: Request, token: str, expires: int) -> None:
    response.set_cookie(
        auth.COOKIE,
        token,
        httponly=True,
        samesite="lax",
        path="/",
        max_age=auth.SESSION_DAYS * 86_400,
        expires=expires,
        # Su http (rete di casa) il cookie «secure» non arriverebbe: lo si usa solo su https.
        secure=request.headers.get("x-forwarded-proto") == "https",
    )


@router.get("/status", response_model=AuthStatusOut)
async def auth_status(session: SessionDep, cookie: SessionCookie = None) -> AuthStatusOut:
    state = await auth.load_state(session)
    return AuthStatusOut(
        enabled=state.enabled,
        authenticated=not state.enabled or auth.valid_token(cookie, state) is not None,
    )


@router.post("/login", response_model=AuthStatusOut)
async def login(
    session: SessionDep, body: LoginIn, request: Request, response: Response
) -> AuthStatusOut:
    state = await auth.load_state(session)
    if not state.enabled:
        return AuthStatusOut(enabled=False, authenticated=True)
    if not auth.throttle.allowed():
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Troppi tentativi: riprova tra un minuto"
        )
    if not auth.verify_password(body.password, state.password_hash):
        auth.throttle.failed()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Password sbagliata")
    token, expires = auth.issue_token(state)
    _set_cookie(response, request, token, expires)
    return AuthStatusOut(enabled=True, authenticated=True)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(response: Response) -> Response:
    response.delete_cookie(auth.COOKIE, path="/")
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.put("/password", response_model=AuthStatusOut)
async def set_password(
    session: SessionDep,
    body: PasswordIn,
    request: Request,
    response: Response,
    cookie: SessionCookie = None,
) -> AuthStatusOut:
    """Imposta o cambia la password. Cambiandola si chiudono tutte le altre sessioni."""
    state = await auth.load_state(session)
    if state.enabled and not auth.verify_password(body.current_password or "", state.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "La password attuale non è giusta")
    new = auth.AuthState(True, auth.hash_password(body.new_password), state.version + 1)
    await auth.save_state(session, new)
    token, expires = auth.issue_token(new)
    _set_cookie(response, request, token, expires)
    return AuthStatusOut(enabled=True, authenticated=True)


@router.delete("/password", response_model=AuthStatusOut)
async def disable(session: SessionDep, body: DisableIn, response: Response) -> AuthStatusOut:
    state = await auth.load_state(session)
    if state.enabled and not auth.verify_password(body.current_password, state.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "La password attuale non è giusta")
    await auth.save_state(session, auth.AuthState(False, "", state.version + 1))
    response.delete_cookie(auth.COOKIE, path="/")
    return AuthStatusOut(enabled=False, authenticated=True)
