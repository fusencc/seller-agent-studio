"""Loopback-only Anthropic facade for Kimi Open Platform."""

import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
import httpx

from app.ai.openai_anthropic_adapter import (
    anthropic_to_openai,
    openai_stream_to_anthropic,
    openai_to_anthropic,
)

router = APIRouter(prefix='/api/kimi-openai', tags=['kimi-openai'])

_UPSTREAM = 'https://api.moonshot.cn/v1/chat/completions'
_LOOPBACK = {'127.0.0.1', '::1'}


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=None)


def _error(status: int, message: str) -> JSONResponse:
    kind = 'authentication_error' if status in (401, 403) else 'api_error'
    return JSONResponse(
        status_code=status,
        content={
            'type': 'error',
            'error': {'type': kind, 'message': message},
        },
    )


def _key(request: Request) -> str:
    key = request.headers.get('x-api-key', '').strip()
    authorization = request.headers.get('authorization', '').strip()
    if not key and authorization.lower().startswith('bearer '):
        key = authorization[7:].strip()
    return key


def _upstream_error(response: httpx.Response) -> JSONResponse:
    try:
        data = response.json()
    except (json.JSONDecodeError, ValueError):
        message = response.text.strip()[:300]
    else:
        error = data.get('error') if isinstance(data, dict) else None
        if isinstance(error, dict):
            message = str(error.get('message') or error)
        else:
            message = str(error or data)
    return _error(response.status_code, message)


async def _send_upstream(
    client: httpx.AsyncClient, api_key: str, payload: dict
) -> httpx.Response:
    upstream_request = client.build_request(
        'POST',
        _UPSTREAM,
        headers={
            'Authorization': f'Bearer {api_key}',
            'Content-Type': 'application/json',
        },
        json=payload,
    )
    return await client.send(
        upstream_request, stream=bool(payload.get('stream'))
    )


@router.post('/v1/messages')
async def messages(request: Request):
    """Translate one local Claude Code request to Kimi OpenAI chat."""
    client_host = request.client.host if request.client else ''
    if client_host not in _LOOPBACK:
        return _error(403, 'Kimi adapter accepts loopback requests only.')
    api_key = _key(request)
    if not api_key:
        return _error(401, 'API key is required.')

    payload = await request.json()
    openai_payload = anthropic_to_openai(payload)
    requested_model = str(openai_payload.get('model') or 'kimi-k3')
    client = _client()
    try:
        response = await _send_upstream(client, api_key, openai_payload)
    except httpx.HTTPError as exc:
        await client.aclose()
        return _error(502, f'Could not reach Kimi Open Platform: {exc}')

    if response.status_code != 200:
        await response.aread()
        result = _upstream_error(response)
        await response.aclose()
        await client.aclose()
        return result

    if openai_payload.get('stream'):
        return StreamingResponse(
            openai_stream_to_anthropic(response, client, requested_model),
            media_type='text/event-stream',
        )

    await response.aread()
    try:
        data = response.json()
    except (json.JSONDecodeError, ValueError):
        result = _error(502, 'Kimi returned a non-JSON response.')
    else:
        result = JSONResponse(
            openai_to_anthropic(data, requested_model)
        )
    await response.aclose()
    await client.aclose()
    return result
