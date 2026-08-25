"""Translate Claude Code's Anthropic Messages traffic to OpenAI chat.

Kimi Open Platform exposes ``/v1/chat/completions`` while the project's
agent runtime is Claude Code, which speaks Anthropic Messages.  The local
router uses these pure helpers to bridge the two protocols without changing
the DeepSeek and other Anthropic-compatible profiles.
"""

from collections.abc import AsyncIterator
import json
from typing import Any

import httpx


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        return ''
    return '\n'.join(
        str(block.get('text', ''))
        for block in value
        if isinstance(block, dict) and block.get('type') == 'text'
    )


def _user_blocks(blocks: list[dict]) -> list[dict]:
    content: list[dict] = []
    for block in blocks:
        kind = block.get('type')
        if kind == 'text':
            content.append({'type': 'text', 'text': str(block.get('text', ''))})
        elif kind == 'image':
            source = block.get('source') or {}
            if source.get('type') == 'base64':
                url = (
                    f"data:{source.get('media_type', 'image/png')};base64,"
                    f"{source.get('data', '')}"
                )
            else:
                url = str(source.get('url', ''))
            if url:
                content.append({'type': 'image_url', 'image_url': {'url': url}})
    return content


def _tool_result_content(value: Any) -> str:
    if isinstance(value, str):
        return value
    text = _text(value)
    if text:
        return text
    return json.dumps(value, ensure_ascii=False)


def _messages(messages: list[dict]) -> list[dict]:
    converted: list[dict] = []
    for message in messages:
        role = message.get('role')
        content = message.get('content', '')
        if isinstance(content, str):
            converted.append({'role': role, 'content': content})
            continue
        if not isinstance(content, list):
            converted.append({'role': role, 'content': str(content)})
            continue

        if role == 'assistant':
            text_parts = [
                str(block.get('text', ''))
                for block in content
                if isinstance(block, dict) and block.get('type') == 'text'
            ]
            calls = []
            for block in content:
                if not isinstance(block, dict) or block.get('type') != 'tool_use':
                    continue
                calls.append({
                    'id': str(block.get('id', '')),
                    'type': 'function',
                    'function': {
                        'name': str(block.get('name', '')),
                        'arguments': json.dumps(
                            block.get('input') or {}, ensure_ascii=False
                        ),
                    },
                })
            converted_message: dict[str, Any] = {
                'role': 'assistant',
                'content': '\n'.join(part for part in text_parts if part) or None,
            }
            if calls:
                converted_message['tool_calls'] = calls
            converted.append(converted_message)
            continue

        pending_user: list[dict] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get('type') == 'tool_result':
                if pending_user:
                    converted.append({'role': 'user', 'content': pending_user})
                    pending_user = []
                converted.append({
                    'role': 'tool',
                    'tool_call_id': str(block.get('tool_use_id', '')),
                    'content': _tool_result_content(block.get('content', '')),
                })
            else:
                pending_user.extend(_user_blocks([block]))
        if pending_user:
            converted.append({'role': 'user', 'content': pending_user})
    return converted


def anthropic_to_openai(payload: dict) -> dict:
    """Convert one Anthropic Messages request to Chat Completions."""
    messages = _messages(payload.get('messages') or [])
    system = _text(payload.get('system'))
    if system:
        messages.insert(0, {'role': 'system', 'content': system})

    result: dict[str, Any] = {
        'model': payload.get('model') or 'kimi-k3',
        'messages': messages,
        'max_tokens': payload.get('max_tokens', 4096),
        'stream': bool(payload.get('stream')),
    }
    if result['stream']:
        result['stream_options'] = {'include_usage': True}
    if payload.get('stop_sequences'):
        result['stop'] = payload['stop_sequences']
    thinking = payload.get('thinking')
    if isinstance(thinking, dict):
        thinking_type = thinking.get('type')
        if thinking_type == 'disabled':
            result['thinking'] = {'type': 'disabled'}
        elif thinking_type in ('adaptive', 'enabled'):
            result['thinking'] = {'type': 'enabled'}

    tools = []
    for tool in payload.get('tools') or []:
        tools.append({
            'type': 'function',
            'function': {
                'name': tool.get('name'),
                'description': tool.get('description', ''),
                'parameters': tool.get('input_schema') or {
                    'type': 'object',
                    'properties': {},
                },
            },
        })
    if tools:
        result['tools'] = tools

    choice = payload.get('tool_choice')
    if isinstance(choice, dict):
        kind = choice.get('type')
        if kind in ('auto', 'none'):
            result['tool_choice'] = kind
        elif kind == 'tool' and choice.get('name'):
            result['tool_choice'] = {
                'type': 'function',
                'function': {'name': choice['name']},
            }
        elif kind == 'any':
            # Kimi currently does not accept OpenAI's ``required`` value.
            result['tool_choice'] = 'auto'

    # Kimi K3 only accepts its fixed sampling configuration.  Claude Code's
    # temperature/top-p knobs must not be forwarded.
    return result


def _stop_reason(reason: str | None) -> str:
    return {
        'length': 'max_tokens',
        'tool_calls': 'tool_use',
    }.get(reason or '', 'end_turn')


def openai_to_anthropic(data: dict, requested_model: str) -> dict:
    """Convert a non-streaming Chat Completions response."""
    choice = (data.get('choices') or [{}])[0]
    message = choice.get('message') or {}
    content = []
    if message.get('content'):
        content.append({'type': 'text', 'text': str(message['content'])})
    for call in message.get('tool_calls') or []:
        function = call.get('function') or {}
        raw_arguments = function.get('arguments') or '{}'
        try:
            arguments = json.loads(raw_arguments)
        except (TypeError, json.JSONDecodeError):
            arguments = {'raw': str(raw_arguments)}
        content.append({
            'type': 'tool_use',
            'id': call.get('id'),
            'name': function.get('name'),
            'input': arguments,
        })
    usage = data.get('usage') or {}
    return {
        'id': data.get('id') or 'msg_kimi_openai',
        'type': 'message',
        'role': 'assistant',
        'model': data.get('model') or requested_model,
        'content': content,
        'stop_reason': _stop_reason(choice.get('finish_reason')),
        'stop_sequence': None,
        'usage': {
            'input_tokens': usage.get('prompt_tokens', 0),
            'output_tokens': usage.get('completion_tokens', 0),
        },
    }


def _event(name: str, data: dict) -> str:
    return f'event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n'


async def openai_stream_to_anthropic(
    response: httpx.Response,
    client: httpx.AsyncClient,
    requested_model: str,
) -> AsyncIterator[str]:
    """Convert an OpenAI SSE stream to Anthropic SSE events."""
    started = False
    message_id = 'msg_kimi_openai'
    model = requested_model
    next_block = 0
    text_block: int | None = None
    tool_blocks: dict[int, int] = {}
    open_blocks: list[int] = []
    finish_reason: str | None = None
    usage: dict = {}
    try:
        async for line in response.aiter_lines():
            if not line.startswith('data:'):
                continue
            raw = line[5:].strip()
            if not raw or raw == '[DONE]':
                continue
            chunk = json.loads(raw)
            message_id = chunk.get('id') or message_id
            model = chunk.get('model') or model
            if not started:
                started = True
                yield _event('message_start', {
                    'type': 'message_start',
                    'message': {
                        'id': message_id,
                        'type': 'message',
                        'role': 'assistant',
                        'model': model,
                        'content': [],
                        'stop_reason': None,
                        'stop_sequence': None,
                        'usage': {'input_tokens': 0, 'output_tokens': 0},
                    },
                })
            if chunk.get('usage'):
                usage = chunk['usage']
            choice = (chunk.get('choices') or [{}])[0]
            delta = choice.get('delta') or {}
            if delta.get('content') is not None:
                if text_block is None:
                    text_block = next_block
                    next_block += 1
                    open_blocks.append(text_block)
                    yield _event('content_block_start', {
                        'type': 'content_block_start',
                        'index': text_block,
                        'content_block': {'type': 'text', 'text': ''},
                    })
                if delta.get('content'):
                    yield _event('content_block_delta', {
                        'type': 'content_block_delta',
                        'index': text_block,
                        'delta': {
                            'type': 'text_delta',
                            'text': str(delta['content']),
                        },
                    })
            for call in delta.get('tool_calls') or []:
                call_index = int(call.get('index', 0))
                function = call.get('function') or {}
                if call_index not in tool_blocks:
                    block_index = next_block
                    next_block += 1
                    tool_blocks[call_index] = block_index
                    open_blocks.append(block_index)
                    yield _event('content_block_start', {
                        'type': 'content_block_start',
                        'index': block_index,
                        'content_block': {
                            'type': 'tool_use',
                            'id': call.get('id') or f'call_{call_index}',
                            'name': function.get('name') or 'tool',
                            'input': {},
                        },
                    })
                arguments = function.get('arguments')
                if arguments:
                    yield _event('content_block_delta', {
                        'type': 'content_block_delta',
                        'index': tool_blocks[call_index],
                        'delta': {
                            'type': 'input_json_delta',
                            'partial_json': str(arguments),
                        },
                    })
            if choice.get('finish_reason'):
                finish_reason = choice['finish_reason']

        if not started:
            yield _event('message_start', {
                'type': 'message_start',
                'message': {
                    'id': message_id,
                    'type': 'message',
                    'role': 'assistant',
                    'model': model,
                    'content': [],
                    'stop_reason': None,
                    'stop_sequence': None,
                    'usage': {'input_tokens': 0, 'output_tokens': 0},
                },
            })
        if not open_blocks:
            open_blocks.append(0)
            yield _event('content_block_start', {
                'type': 'content_block_start',
                'index': 0,
                'content_block': {'type': 'text', 'text': ''},
            })
        for block_index in open_blocks:
            yield _event('content_block_stop', {
                'type': 'content_block_stop',
                'index': block_index,
            })
        yield _event('message_delta', {
            'type': 'message_delta',
            'delta': {
                'stop_reason': _stop_reason(finish_reason),
                'stop_sequence': None,
            },
            'usage': {'output_tokens': usage.get('completion_tokens', 0)},
        })
        yield _event('message_stop', {'type': 'message_stop'})
    finally:
        await response.aclose()
        await client.aclose()
