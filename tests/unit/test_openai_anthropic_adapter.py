"""Protocol-contract tests for the Kimi OpenAI adapter."""

import json

import httpx
import pytest

from app.ai.openai_anthropic_adapter import (
    anthropic_to_openai,
    openai_stream_to_anthropic,
    openai_to_anthropic,
)

pytestmark = pytest.mark.unit


def test_anthropic_request_maps_messages_images_and_tools():
    result = anthropic_to_openai({
        'model': 'kimi-k3',
        'max_tokens': 2048,
        'temperature': 0,
        'thinking': {'type': 'adaptive'},
        'system': [{'type': 'text', 'text': 'Use tools.'}],
        'messages': [
            {
                'role': 'user',
                'content': [
                    {'type': 'text', 'text': 'Inspect this'},
                    {
                        'type': 'image',
                        'source': {
                            'type': 'base64',
                            'media_type': 'image/png',
                            'data': 'AAAA',
                        },
                    },
                ],
            },
            {
                'role': 'assistant',
                'content': [
                    {
                        'type': 'tool_use',
                        'id': 'toolu_1',
                        'name': 'lookup',
                        'input': {'q': 'x'},
                    }
                ],
            },
            {
                'role': 'user',
                'content': [
                    {
                        'type': 'tool_result',
                        'tool_use_id': 'toolu_1',
                        'content': 'done',
                    }
                ],
            },
        ],
        'tools': [
            {
                'name': 'lookup',
                'description': 'Look up a value',
                'input_schema': {
                    'type': 'object',
                    'properties': {'q': {'type': 'string'}},
                },
            }
        ],
        'tool_choice': {'type': 'any'},
    })

    assert result['model'] == 'kimi-k3'
    assert result['messages'][0] == {
        'role': 'system',
        'content': 'Use tools.',
    }
    assert result['messages'][1]['content'][1]['image_url']['url'].startswith(
        'data:image/png;base64,'
    )
    assert result['messages'][2]['tool_calls'][0]['function']['arguments'] == (
        '{"q": "x"}'
    )
    assert result['messages'][3] == {
        'role': 'tool',
        'tool_call_id': 'toolu_1',
        'content': 'done',
    }
    assert result['tools'][0]['function']['parameters']['type'] == 'object'
    assert result['tool_choice'] == 'auto'
    assert result['thinking'] == {'type': 'enabled'}
    assert 'temperature' not in result


def test_disabled_thinking_is_preserved():
    result = anthropic_to_openai({
        'model': 'kimi-k3',
        'messages': [{'role': 'user', 'content': 'ping'}],
        'thinking': {'type': 'disabled'},
    })
    assert result['thinking'] == {'type': 'disabled'}


def test_openai_response_maps_text_tool_call_and_usage():
    result = openai_to_anthropic(
        {
            'id': 'chatcmpl_1',
            'model': 'kimi-k3',
            'choices': [
                {
                    'finish_reason': 'tool_calls',
                    'message': {
                        'content': 'Checking',
                        'tool_calls': [
                            {
                                'id': 'call_1',
                                'function': {
                                    'name': 'lookup',
                                    'arguments': '{"q":"x"}',
                                },
                            }
                        ],
                    },
                }
            ],
            'usage': {'prompt_tokens': 12, 'completion_tokens': 5},
        },
        'kimi-k3',
    )

    assert result['content'] == [
        {'type': 'text', 'text': 'Checking'},
        {
            'type': 'tool_use',
            'id': 'call_1',
            'name': 'lookup',
            'input': {'q': 'x'},
        },
    ]
    assert result['stop_reason'] == 'tool_use'
    assert result['usage'] == {'input_tokens': 12, 'output_tokens': 5}


class _Client:
    closed = False

    async def aclose(self):
        self.closed = True


async def test_stream_maps_text_and_tool_argument_deltas():
    chunks = [
        {
            'id': 'chatcmpl_2',
            'model': 'kimi-k3',
            'choices': [{'delta': {'content': 'Hi'}, 'finish_reason': None}],
        },
        {
            'id': 'chatcmpl_2',
            'model': 'kimi-k3',
            'choices': [
                {
                    'delta': {
                        'tool_calls': [
                            {
                                'index': 0,
                                'id': 'call_2',
                                'function': {
                                    'name': 'lookup',
                                    'arguments': '{"q":',
                                },
                            }
                        ]
                    },
                    'finish_reason': None,
                }
            ],
        },
        {
            'id': 'chatcmpl_2',
            'model': 'kimi-k3',
            'choices': [
                {
                    'delta': {
                        'tool_calls': [
                            {
                                'index': 0,
                                'function': {'arguments': '"x"}'},
                            }
                        ]
                    },
                    'finish_reason': 'tool_calls',
                }
            ],
            'usage': {'completion_tokens': 7},
        },
    ]
    body = ''.join(
        f'data: {json.dumps(chunk)}\n\n' for chunk in chunks
    ) + 'data: [DONE]\n\n'
    response = httpx.Response(200, content=body.encode())
    client = _Client()

    output = ''.join([
        event
        async for event in openai_stream_to_anthropic(
            response, client, 'kimi-k3'
        )
    ])

    assert 'event: message_start' in output
    assert '"type": "text_delta", "text": "Hi"' in output
    assert '"type": "input_json_delta", "partial_json": "{\\"q\\":"' in output
    assert '"partial_json": "\\"x\\"}"' in output
    assert '"stop_reason": "tool_use"' in output
    assert '"output_tokens": 7' in output
    assert client.closed is True
