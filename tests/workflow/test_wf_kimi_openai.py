"""Workflow tests for the loopback Kimi Open Platform adapter."""

import json

import httpx
import pytest

from app.routers import kimi_openai

pytestmark = pytest.mark.workflow


def _mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_non_streaming_request_forwards_bearer_and_translates(
    admin_client, monkeypatch
):
    captured = {}

    def handler(request: httpx.Request):
        captured['url'] = str(request.url)
        captured['authorization'] = request.headers.get('authorization')
        captured['body'] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                'id': 'chatcmpl_live',
                'model': 'kimi-k3',
                'choices': [
                    {
                        'finish_reason': 'stop',
                        'message': {'role': 'assistant', 'content': 'pong'},
                    }
                ],
                'usage': {'prompt_tokens': 5, 'completion_tokens': 1},
            },
        )

    monkeypatch.setattr(kimi_openai, '_client', lambda: _mock_client(handler))
    response = await admin_client.post(
        '/api/kimi-openai/v1/messages',
        headers={'x-api-key': 'sk-test'},
        json={
            'model': 'kimi-k3',
            'max_tokens': 64,
            'messages': [{'role': 'user', 'content': 'ping'}],
        },
    )

    assert response.status_code == 200
    assert response.json()['content'] == [{'type': 'text', 'text': 'pong'}]
    assert captured['url'].endswith('/v1/chat/completions')
    assert captured['authorization'] == 'Bearer sk-test'
    assert captured['body']['model'] == 'kimi-k3'


async def test_streaming_request_returns_anthropic_events(
    admin_client, monkeypatch
):
    body = (
        'data: {"id":"c1","model":"kimi-k3","choices":'
        '[{"delta":{"content":"pong"},"finish_reason":null}]}\n\n'
        'data: {"id":"c1","model":"kimi-k3","choices":'
        '[{"delta":{},"finish_reason":"stop"}],'
        '"usage":{"completion_tokens":1}}\n\n'
        'data: [DONE]\n\n'
    )

    def handler(_request: httpx.Request):
        return httpx.Response(200, content=body.encode())

    monkeypatch.setattr(kimi_openai, '_client', lambda: _mock_client(handler))
    response = await admin_client.post(
        '/api/kimi-openai/v1/messages',
        headers={'x-api-key': 'sk-test'},
        json={
            'model': 'kimi-k3',
            'max_tokens': 64,
            'stream': True,
            'messages': [{'role': 'user', 'content': 'ping'}],
        },
    )

    assert response.status_code == 200
    assert 'event: message_start' in response.text
    assert 'event: content_block_delta' in response.text
    assert 'event: message_stop' in response.text


async def test_missing_key_is_rejected_without_upstream_call(admin_client):
    response = await admin_client.post(
        '/api/kimi-openai/v1/messages',
        json={
            'model': 'kimi-k3',
            'messages': [{'role': 'user', 'content': 'ping'}],
        },
    )
    assert response.status_code == 401
