"""Configurable AI provider abstraction with safe fallback and timeout handling."""

import json
import logging
import os
import urllib.error
import urllib.request

from flask import current_app, has_app_context

from app.services import local_nlu_service
from app.services.ai_response import SYSTEM_INSTRUCTION, clean_response

logger = logging.getLogger(__name__)

_EXTERNAL_PROVIDERS = {'openai', 'openai_compatible', 'external'}
_SUPPORTED_PROVIDERS = {'local', 'disabled', *_EXTERNAL_PROVIDERS}


class AIProviderError(RuntimeError):
    """Base error for controlled AI provider failures."""


class AIProviderDisabledError(AIProviderError):
    """Raised when AI_PROVIDER is explicitly set to disabled."""


class AIProviderUnavailableError(AIProviderError):
    """Raised when an external AI provider is misconfigured or unreachable."""


def _get_setting(key: str, default=None):
    if has_app_context():
        value = current_app.config.get(key)
        if value is not None:
            return value
    return os.environ.get(key, default)


def get_ai_provider() -> str:
    """Return normalized AI provider name ('local', 'disabled', or external)."""
    raw = str(_get_setting('AI_PROVIDER', 'local') or 'local').strip().lower()
    if raw in _SUPPORTED_PROVIDERS:
        return raw
    return 'disabled'


def is_ai_enabled() -> bool:
    """Return True when AI features are enabled."""
    return get_ai_provider() != 'disabled'


def _call_external_chat(prompt: str, system_instruction: str) -> str:
    """Send a chat completion request to an OpenAI-compatible HTTP endpoint."""
    api_key = str(_get_setting('AI_API_KEY', '') or '').strip()
    if not api_key:
        raise AIProviderUnavailableError('AI_API_KEY belum dikonfigurasi untuk provider AI eksternal.')

    model = str(_get_setting('AI_MODEL', '') or 'gpt-4o-mini').strip()
    base_url = str(
        _get_setting('AI_BASE_URL', '') or 'https://api.openai.com/v1/chat/completions'
    ).strip()
    try:
        timeout = int(_get_setting('AI_TIMEOUT', 15) or 15)
        if timeout <= 0:
            timeout = 15
    except (TypeError, ValueError):
        timeout = 15

    payload = json.dumps({
        'model': model,
        'messages': [
            {'role': 'system', 'content': system_instruction},
            {'role': 'user', 'content': prompt},
        ],
    }).encode('utf-8')

    req = urllib.request.Request(
        base_url,
        data=payload,
        headers={
            'Content-Type': 'application/json',
            'Authorization': f'Bearer {api_key}',
        },
        method='POST',
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_body = resp.read().decode('utf-8')
        data = json.loads(raw_body)
        content = data['choices'][0]['message']['content']
        if not isinstance(content, str) or not content.strip():
            raise AIProviderUnavailableError('Respons dari provider AI kosong.')
        return clean_response(content)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, IndexError, TypeError, ValueError) as exc:
        # Never log api_key or full request headers.
        logger.warning('Permintaan ke provider AI eksternal gagal (%s)', type(exc).__name__)
        raise AIProviderUnavailableError('Layanan AI eksternal sedang tidak tersedia.') from exc


def generate_inventory_insight(metrics: dict) -> dict:
    """Generate inventory insight using configured AI provider."""
    provider = get_ai_provider()
    if provider == 'disabled':
        raise AIProviderDisabledError('Layanan AI dinonaktifkan (AI_PROVIDER=disabled).')

    if provider in _EXTERNAL_PROVIDERS:
        prompt = (
            'Buat ringkasan singkat kondisi stok toko berdasarkan data berikut: '
            f"total_barang={metrics.get('total_barang', 0)}, "
            f"perlu_restok={metrics.get('jumlah_barang_direstok', 0)}, "
            f"estimasi_anggaran=Rp {metrics.get('total_anggaran_restok_formatted', '0')}."
        )
        insight_text = _call_external_chat(prompt, SYSTEM_INSTRUCTION)
        return {'insight': insight_text, 'sumber': provider}

    return local_nlu_service.generate_executive_insights(metrics)


def generate_copilot_reply(query: str, history: list, store_context: dict) -> dict:
    """Generate copilot reply using configured AI provider."""
    provider = get_ai_provider()
    if provider == 'disabled':
        raise AIProviderDisabledError('Layanan AI dinonaktifkan (AI_PROVIDER=disabled).')

    if provider in _EXTERNAL_PROVIDERS:
        context_summary = (
            f"Total barang: {store_context.get('total_barang', 0)}, "
            f"Transaksi hari ini: {store_context.get('penjualan_hari_ini_transaksi', 0)}, "
            f"Omzet hari ini: Rp {store_context.get('penjualan_hari_ini_omzet', '0.00')}, "
            f"Perlu restok: {store_context.get('total_barang_restok', 0)}."
        )
        reply_text = _call_external_chat(
            f'Konteks toko: {context_summary}\nPertanyaan: {query}',
            SYSTEM_INSTRUCTION,
        )
        return {'reply': reply_text, 'sumber': provider}

    return local_nlu_service.ask_copilot(
        query, history, store_context, system_instruction=SYSTEM_INSTRUCTION
    )
