#!/usr/bin/env python3
"""Extrahiert Tags direkt aus einem PDF: Seiten werden als Bilder an ein
Vision-Modell (Ollama) geschickt, damit Tabellen und Grafiken mit einfließen.

Beispiele:
    python3 pdf_tags.py /run/media/joerg/Volume/srm_work/pdfs/1003133.pdf
    python3 pdf_tags.py document.pdf --pages 1-5 --dpi 120 --model qwen3.5:9b
    python3 pdf_tags.py --download-list pdf_download_list.json --pdf-dir pdfs \\
        --limit 10 --output pdf_tags.jsonl

Batch-Modus verarbeitet die Downloadliste und schreibt JSONL (eine Zeile pro
PDF: {"volf": ..., "tags": [...]} oder {"volf": ..., "error": ...}).
Bereits verarbeitete volf-Werte werden bei erneutem Aufruf übersprungen.

Hinweise für größere Läufe:
- Pro Request werden höchstens --max-images Seiten geschickt (Standard 3),
  damit die Requests nicht zu groß werden und der Rechner nicht überlastet.
- PDFs größer als --max-pdf-mb (Standard 50 MB) werden übersprungen.
- Generische Terms (z.B. Leipzig, Stadtrat) werden per Blacklist gefiltert;
  mit --blacklist-file lassen sich weitere Terms ergänzen.
"""
import argparse
import base64
import glob
import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.request

DEFAULT_BLACKLIST = {
    'leipzig', 'stadtrat', 'ratsversammlung', 'stadt', 'gemeinde',
    'beschluss', 'vorlage', 'drucksache', 'antrag', 'sitzung',
}

PROMPT = """Du bist ein Assistent für kommunale Verwaltungsdokumente in Leipzig.
Die folgenden Bilder sind Seiten eines PDFs. Extrahiere die 5 wichtigsten
fachlichen Begriffe (Tags) aus dem Dokument. Beachte dabei auch Tabellen und
Grafiken. Regeln:
- Auf Deutsch, prägnant, als Fachbegriffe oder Substantive.
- Keine Personennamen und keine Meta-Begriffe wie "Vorlage" oder "Beschluss".
- Keine generischen Begriffe wie "Leipzig", "Stadtrat" oder "Ratsversammlung".
Antworte ausschließlich mit JSON im Format: {"tags": ["Tag 1", "Tag 2", ...]}
"""


def post_json(url, payload, timeout=600):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json'},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode('utf-8'))
    except urllib.error.HTTPError as error:
        detail = error.read().decode('utf-8', errors='replace')[:300]
        raise RuntimeError(f'HTTP {error.code}: {detail}') from error


def render_pages(pdf_path, pages, dpi, workdir):
    first, last = pages.split('-') if '-' in pages else (pages, pages)
    # LD_LIBRARY_PATH entfernen, damit pdftoppm nicht die falschen Bibliotheken lädt.
    env = {key: value for key, value in os.environ.items() if key != 'LD_LIBRARY_PATH'}
    subprocess.run(
        ['pdftoppm', '-f', first, '-l', last, '-png', '-r', str(dpi), pdf_path,
         os.path.join(workdir, 'page')],
        check=True,
        env=env,
    )
    return sorted(glob.glob(os.path.join(workdir, 'page*.png')))


def parse_tags(content):
    content = content.strip()
    if content.startswith('```'):
        content = content.strip('`').removeprefix('json').strip()
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        raise SystemExit(f'Modellantwort ist kein JSON: {content[:500]}')
    if isinstance(data, dict):
        data = data.get('tags', [])
    return data


def request_tags(endpoint, model, images):
    encoded = [base64.b64encode(open(image, 'rb').read()).decode() for image in images]
    result = post_json(f'{endpoint}/api/chat', {
        'model': model,
        'messages': [{'role': 'user', 'content': PROMPT, 'images': encoded}],
        'stream': False,
        'format': 'json',
        'think': False,
        'options': {'num_predict': 500},
    })
    return parse_tags(result['message']['content'])


def is_blacklisted(tag, blacklist):
    normalized = tag.strip().lower()
    return any(re.search(rf'\b{re.escape(word)}\b', normalized) for word in blacklist)


def load_blacklist(path):
    blacklist = set(DEFAULT_BLACKLIST)
    if path:
        with open(path, encoding='utf-8') as file:
            blacklist.update(line.strip().lower() for line in file if line.strip())
    return blacklist


def extract_tags(pdf_path, endpoint, model, pages, dpi, max_images, blacklist, max_tags):
    with tempfile.TemporaryDirectory() as workdir:
        images = render_pages(pdf_path, pages, dpi, workdir)
        if not images:
            raise SystemExit(f'Keine Seiten gerendert: {pdf_path}')
        candidates = []
        for start in range(0, len(images), max_images):
            chunk = images[start:start + max_images]
            candidates.extend(request_tags(endpoint, model, chunk))
        candidates = [tag for tag in candidates if not is_blacklisted(tag, blacklist)]
        # Tags, die in mehreren Seitenblöcken genannt werden, gelten als relevanter.
        counts = {}
        order = {}
        for tag in candidates:
            counts[tag] = counts.get(tag, 0) + 1
            order.setdefault(tag, len(order))
        ranked = sorted(counts, key=lambda tag: (-counts[tag], order[tag]))
        return {'tags': ranked[:max_tags]}


def run_batch(download_list_path, pdf_dir, limit, output_path, endpoint, model,
              pages, dpi, max_images, blacklist, max_tags, max_pdf_mb):
    with open(download_list_path, encoding='utf-8') as file:
        entries = json.load(file)
    done = set()
    if os.path.exists(output_path):
        with open(output_path, encoding='utf-8') as file:
            for line in file:
                if line.strip():
                    done.add(json.loads(line)['volf'])

    processed = 0
    with open(output_path, 'a', encoding='utf-8') as out:
        for volf, _url in entries:
            if limit and processed >= limit:
                break
            if volf in done:
                continue
            pdf_path = os.path.join(pdf_dir, f'{volf}.pdf')
            if not os.path.exists(pdf_path):
                print(f'{volf}: PDF fehlt, übersprungen', flush=True)
                continue
            if max_pdf_mb and os.path.getsize(pdf_path) > max_pdf_mb * 1024 * 1024:
                print(f'{volf}: PDF größer als {max_pdf_mb} MB, übersprungen', flush=True)
                continue
            try:
                result = extract_tags(pdf_path, endpoint, model, pages, dpi,
                                      max_images, blacklist, max_tags)
                record = {'volf': volf, 'tags': result['tags']}
            except Exception as error:  # Batch soll bei Einzel Fehlern weiterlaufen
                record = {'volf': volf, 'error': str(error)}
            out.write(json.dumps(record, ensure_ascii=False) + '\n')
            out.flush()
            processed += 1
            print(f'{volf}: {record}', flush=True)
    print(f'Fertig: {processed} PDFs verarbeitet -> {output_path}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pdf_file', nargs='?', help='Pfad zur PDF-Datei (Single-Modus)')
    parser.add_argument('--download-list', help='JSON-Liste [volf, url] für Batch-Modus')
    parser.add_argument('--pdf-dir', help='Verzeichnis mit <volf>.pdf Dateien (Batch)')
    parser.add_argument('--output', help='JSONL-Zieldatei (Batch)')
    parser.add_argument('--limit', type=int, default=0, help='Maximale PDFs im Batch (0 = alle)')
    parser.add_argument('--model', default='qwen3.5:9b')
    parser.add_argument('--endpoint', default='http://localhost:11434')
    parser.add_argument('--pages', default='1-3', help='Seitenbereich, z.B. 1-3 oder 4')
    parser.add_argument('--dpi', type=int, default=100)
    parser.add_argument('--max-images', type=int, default=3,
                        help='Maximale Seitenbilder pro Request')
    parser.add_argument('--max-tags', type=int, default=5, help='Anzahl Tags pro PDF')
    parser.add_argument('--max-pdf-mb', type=int, default=50,
                        help='Größere PDFs werden übersprungen (0 = keine Grenze)')
    parser.add_argument('--blacklist-file', help='Datei mit weiteren zu filternden Terms')
    args = parser.parse_args()

    blacklist = load_blacklist(args.blacklist_file)
    if args.download_list:
        if not args.pdf_dir or not args.output:
            parser.error('--pdf-dir und --output sind im Batch-Modus erforderlich')
        run_batch(args.download_list, args.pdf_dir, args.limit, args.output,
                  args.endpoint, args.model, args.pages, args.dpi, args.max_images,
                  blacklist, args.max_tags, args.max_pdf_mb)
        return

    if not args.pdf_file:
        parser.error('PDF-Datei oder --download-list angeben')
    result = extract_tags(args.pdf_file, args.endpoint, args.model, args.pages, args.dpi,
                          args.max_images, blacklist, args.max_tags)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
