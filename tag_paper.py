#!/usr/bin/env python3
"""Extrahiert Tags für einen Paper-Text über ein lokales LLM.

Qualitäts-Testskript (kein Teil der Import-Pipeline). Funktioniert mit
Ollama (Standard) oder einem OpenAI-kompatiblen Endpunkt (z.B. Unsloth Desktop).

Beispiele:
    python3 tag_paper.py data/txts/1000151.txt
    python3 tag_paper.py data/txts/1000151.txt --model qwen2.5:7b
    python3 tag_paper.py text.txt --api openai --endpoint http://localhost:1234 --model <model>
"""
import argparse
import json
import urllib.request

PROMPT = """Du bist ein Assistent für kommunale Verwaltungsdokumente in Leipzig.
Extrahiere die 5 wichtigsten fachlichen Begriffe (Tags) aus dem Text.
Regeln:
- Auf Deutsch, prägnant, als Fachbegriffe oder Substantive
  (z.B. "Haushaltssatzung", "Baugenehmigung", "Stadtentwicklung").
- Keine Personennamen und keine Meta-Begriffe wie "Vorlage" oder "Beschluss".
Antworte ausschließlich mit JSON im Format: {"tags": ["Tag 1", "Tag 2", ...]}

Text:
"""


def post_json(url, payload, timeout=300):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json'},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8'))


def extract_tags(text, endpoint, model, api):
    messages = [{'role': 'user', 'content': PROMPT + text}]
    if api == 'ollama':
        result = post_json(f'{endpoint}/api/chat', {
            'model': model,
            'messages': messages,
            'stream': False,
            'format': 'json',
            # Reasoning-Modelle verbrauchen sonst das Output-Limit mit
            # Gedanken und liefern leeren Content (done_reason: length).
            'think': False,
            'options': {'num_predict': 500},
        })
        content = result['message']['content']
    else:
        result = post_json(f'{endpoint}/v1/chat/completions', {
            'model': model,
            'messages': messages,
            'response_format': {'type': 'json_object'},
        })
        content = result['choices'][0]['message']['content']

    content = content.strip()
    if content.startswith('```'):
        content = content.strip('`').removeprefix('json').strip()
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        raise SystemExit(f'Modellantwort ist kein JSON: {content[:500]}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('txt_file', help='Pfad zu einer Textdatei (z.B. aus data/txts)')
    parser.add_argument('--model', default='qwen3.5:9b', help='Modellname (Ollama)')
    parser.add_argument('--endpoint', default='http://localhost:11434')
    parser.add_argument('--api', choices=['ollama', 'openai'], default='ollama')
    parser.add_argument('--max-chars', type=int, default=12000,
                        help='Maximale Textlänge für das Modell')
    args = parser.parse_args()

    with open(args.txt_file, encoding='utf-8') as file:
        text = file.read(args.max_chars)

    result = extract_tags(text, args.endpoint, args.model, args.api)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
