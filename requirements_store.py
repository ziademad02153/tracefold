"""Requirement documents: upload, text extraction, review of the rules found, and traceability to approved tests.

A document (Word, PDF, Excel, text) is read on this computer; nothing is sent anywhere. Rules are found from explicit
identifiers (REQ-12, SRS-3.1, FR-04 ...) or, when a document has none, from sentences that state an obligation
("shall", "must", "يجب" ...). A person reviews every rule before it counts. Tests are linked to a rule when they name
its identifier (for example a comment `// REQ-12` or a scenario description), and the latest run of each linked test
shows whether the rule currently holds.
"""
import base64
import hashlib
import io
import re
import zipfile
from datetime import datetime, timezone
from uuid import uuid4
from xml.etree import ElementTree

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from execution_core.contracts import ProviderError
from sqlalchemy import Column, JSON, MetaData, String, Table, select, update, delete

MAX_UPLOAD = 15_000_000          # bytes of the original file
MAX_UNPACKED = 60_000_000        # bytes read from inside a Word or Excel file (zip)
MAX_TEXT = 2_000_000             # characters of extracted text kept
MAX_RULES = 600
MAX_PICTURES = 40
KINDS = {'.docx': 'Word', '.pdf': 'PDF', '.xlsx': 'Excel', '.txt': 'Text', '.md': 'Text', '.csv': 'Text'}
IDENTIFIER = re.compile(r'(?<![\w-])((?:REQ|SRS|SYS|SWR|SW|HWR|HW|FR|NFR|UR|SR|PR|CR|SPEC|RQ)[-_.]?\d+(?:[.\-]\d+)*[a-z]?)(?![\w-])', re.I)
OBLIGATION = re.compile(r'\b(shall|must|should|has to|have to|needs? to|is required to|are required to|will not|shall not|must not)\b'
                        r'|(?:يجب|ينبغي|لازم|يلزم|يتعين|لا يجوز|يُمنع|يمنع)', re.I)
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
S = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'


class DocumentError(ValueError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat()


# ------------------------------------------------------------------ text extraction

def _zip_member(archive, name):
    info = archive.getinfo(name)
    if info.file_size > MAX_UNPACKED:
        raise DocumentError('The document is too large once unpacked.')
    return archive.read(info)


def _xml(data):
    if b'<!DOCTYPE' in data[:4000] or b'<!ENTITY' in data[:4000]:
        raise DocumentError('The document contains declarations that are not allowed in Office files.')
    return ElementTree.fromstring(data)


def _docx(data):
    """Paragraphs and table rows of a Word document, in reading order."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        root = _xml(_zip_member(archive, 'word/document.xml'))
    body = root.find(W + 'body')
    segments = []

    def paragraph_text(p):
        return ''.join(t.text or '' for t in p.iter(W + 't')).strip()

    for index, block in enumerate(list(body) if body is not None else []):
        if block.tag == W + 'p':
            text = paragraph_text(block)
            if text:
                style = block.find(f'{W}pPr/{W}pStyle')
                heading = style is not None and 'heading' in (style.get(W + 'val') or '').lower()
                segments.append({'location': f'paragraph {index + 1}', 'text': text, 'heading': heading})
        elif block.tag == W + 'tbl':
            for row_number, row in enumerate(block.iter(W + 'tr'), start=1):
                cells = [' '.join(paragraph_text(p) for p in cell.iter(W + 'p')).strip() for cell in row.iter(W + 'tc')]
                if any(cells):
                    segments.append({'location': f'table row {row_number}', 'text': ' | '.join(c for c in cells), 'cells': cells})
    return segments


def _xlsx(data):
    """Rows of every sheet in an Excel workbook (shared strings and inline text)."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        shared = []
        if 'xl/sharedStrings.xml' in names:
            for item in _xml(_zip_member(archive, 'xl/sharedStrings.xml')).iter(S + 'si'):
                shared.append(''.join(t.text or '' for t in item.iter(S + 't')))
        titles = {}
        if 'xl/workbook.xml' in names:
            for number, sheet in enumerate(_xml(_zip_member(archive, 'xl/workbook.xml')).iter(S + 'sheet'), start=1):
                titles[f'xl/worksheets/sheet{number}.xml'] = sheet.get('name') or f'Sheet{number}'
        segments = []
        for name in sorted((n for n in names if re.fullmatch(r'xl/worksheets/sheet\d+\.xml', n)), key=lambda n: int(re.findall(r'\d+', n)[-1])):
            for row in _xml(_zip_member(archive, name)).iter(S + 'row'):
                cells = []
                for cell in row.iter(S + 'c'):
                    value = cell.find(S + 'v')
                    if cell.get('t') == 's' and value is not None and (value.text or '').isdigit() and int(value.text) < len(shared):
                        cells.append(shared[int(value.text)])
                    elif cell.get('t') == 'inlineStr':
                        cells.append(''.join(t.text or '' for t in cell.iter(S + 't')))
                    elif value is not None:
                        cells.append(value.text or '')
                cells = [c.strip() for c in cells]
                if any(cells):
                    segments.append({'location': f'{titles.get(name, name)} row {row.get("r") or len(segments) + 1}',
                                     'text': ' | '.join(c for c in cells if c), 'cells': cells})
    return segments


def _pdf(data):
    try:
        from pypdf import PdfReader
    except ImportError as failure:
        raise DocumentError('Reading PDF files needs the pypdf package (pip install pypdf). Word, Excel and text files work without it.') from failure
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise DocumentError('The PDF is password-protected. Save an unprotected copy and upload that.')
        pages = [[line.strip() for line in (page.extract_text() or '').splitlines() if line.strip()] for page in reader.pages[:800]]
        furniture, shape = _page_furniture(pages)
        return [{'location': f'page {number}', 'text': line} for number, lines in enumerate(pages, start=1) for line in lines
                if shape(line) not in furniture and not CONTENTS.search(line)]
    except DocumentError:
        raise
    except Exception as failure:  # pypdf raises many types for damaged files
        raise DocumentError('The PDF could not be read. It may be damaged or contain scanned images only.') from failure


def _page_furniture(pages):
    """Headers and footers: the same line (page numbers aside) at the top or bottom of most pages."""
    from collections import Counter
    shape = lambda line: re.sub(r'\d+', '#', line)
    edges = Counter(s for lines in pages for s in {shape(l) for l in lines[:2] + lines[-2:]})
    return {s for s, n in edges.items() if n >= 3 and n * 2 > len(pages) and not IDENTIFIER.search(s)}, shape


# "3.2 Heater ........ 14" in a table of contents names a rule without stating it.
CONTENTS = re.compile(r'(?:\.{4,}|(?:\s\.){4,}|…{2,}|_{5,})\s*\d*\s*$')


def pictures(name, data):
    """Pictures inside a document as (location, base64), for the model that reads pictures, and places nothing could be read from."""
    extension = '.' + name.rsplit('.', 1)[-1].lower()
    found, notes = [], []

    def keep(location, raw):
        if 4000 < len(raw) < 4_000_000 and len(found) < MAX_PICTURES:  # smaller ones are logos and bullets
            found.append({'location': location, 'data': base64.b64encode(raw).decode()})

    if extension in ('.docx', '.xlsx'):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            media = sorted(n for n in archive.namelist() if re.search(r'/media/[^/]+\.(?:png|jpe?g|bmp|webp)$', n, re.I))
            for number, member in enumerate(media, start=1):
                keep(f'picture {number}', _zip_member(archive, member))
            drawn = [n for n in archive.namelist() if re.search(r'/media/[^/]+\.(?:emf|wmf|svg)$', n, re.I)]
            if drawn:
                notes.append(f'{len(drawn)} drawing(s) in a vector format cannot be read')
    elif extension == '.pdf':
        from pypdf import PdfReader
        for number, page in enumerate(PdfReader(io.BytesIO(data)).pages[:800], start=1):
            before = len(found)
            try:
                for image in page.images:
                    picture = image.image
                    if picture is None or min(picture.size) < 80:
                        continue
                    picture.thumbnail((2200, 2200))
                    out = io.BytesIO()
                    picture.convert('RGB').save(out, 'JPEG', quality=85)
                    keep(f'page {number}, picture {len(found) - before + 1}', out.getvalue())
            except Exception:  # damaged or unusual picture formats raise many types
                notes.append(f'page {number}: a picture could not be opened')
            if len((page.extract_text() or '').strip()) < 20 and len(found) == before:
                notes.append(f'page {number}: almost no text; it may be a drawing')
    return found, notes[:40]


def _text(data):
    text = data.decode('utf-8-sig', errors='replace')
    return [{'location': f'line {n}', 'text': line.strip()} for n, line in enumerate(text.splitlines(), start=1) if line.strip()]


def extract(name, data):
    """The text of a document as located segments (paragraphs, table rows, PDF lines)."""
    extension = ('.' + name.rsplit('.', 1)[-1].lower()) if '.' in name else ''
    if extension not in KINDS:
        raise DocumentError('Upload a Word (.docx), PDF, Excel (.xlsx) or text (.txt, .md, .csv) file. Older .doc and .xls files must be saved in the newer format first.')
    if len(data) > MAX_UPLOAD:
        raise DocumentError('The file is larger than 15 MB.')
    try:
        segments = {'.docx': _docx, '.xlsx': _xlsx, '.pdf': _pdf}.get(extension, _text)(data)
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as failure:
        raise DocumentError(f'The file is not a readable {KINDS[extension]} document.') from failure
    total, kept = 0, []
    for segment in segments:
        total += len(segment['text'])
        if total > MAX_TEXT:
            break
        kept.append(segment)
    if not kept and extension not in ('.pdf', '.docx', '.xlsx'):  # those may still hold pictures
        raise DocumentError('No text was found in the document.')
    return KINDS[extension], kept


# ------------------------------------------------------------------ rules

def _clean(text):
    return re.sub(r'\s+', ' ', text).strip(' -–—:|\t')[:2000]


def find_rules(segments):
    """Rules with explicit identifiers when the document has them, otherwise sentences that state an obligation."""
    rules, seen = [], set()
    explicit = [s for s in segments if IDENTIFIER.search(s.get('cells', [s['text']])[0] if s.get('cells') else s['text'][:40])]
    if explicit:
        current = None
        for segment in segments:
            first = segment['cells'][0] if segment.get('cells') else segment['text'][:40]
            match = IDENTIFIER.search(first)
            if match and not segment.get('heading'):
                identifier = match.group(1).upper().replace('_', '-')
                if segment.get('cells'):
                    rest = ' | '.join(c for c in segment['cells'][1:] if c)
                else:
                    rest = segment['text'][match.end():]
                current = {'id': identifier, 'text': _clean(rest), 'location': segment['location'], 'status': 'proposed', 'origin': 'identifier'}
                if not current['text'] or re.fullmatch(r'.{0,80}\s\d{1,3}', current['text']) and CONTENTS.search(segment['text']):
                    current = None
                    continue
                if identifier in seen:
                    current['id'] = f'{identifier}#{sum(r["id"].split("#")[0] == identifier for r in rules) + 1}'
                seen.add(identifier)
                rules.append(current)
            elif current is not None and not segment.get('heading') and not segment.get('cells') and len(current['text']) < 1500 \
                    and not current['text'].endswith(('.', '!', '؟', '?')) and segment['location'].split(' ')[0] == current['location'].split(' ')[0]:
                current['text'] = _clean(current['text'] + ' ' + segment['text'])  # a rule continued on the next line of a PDF
            else:
                current = None
    else:
        for segment in segments:
            for sentence in re.split(r'(?<=[.!?؟])\s+', segment['text']):
                if OBLIGATION.search(sentence) and len(sentence) > 12 and not segment.get('heading'):
                    text = _clean(sentence)
                    if text.lower() not in seen:
                        seen.add(text.lower())
                        rules.append({'id': f'REQ-{len(rules) + 1}', 'text': text, 'location': segment['location'], 'status': 'proposed', 'origin': 'obligation'})
    return [r for r in rules if r['text']][:MAX_RULES]


# ------------------------------------------------------------------ linking tests to rules

TEST_START = re.compile(r'^\s*(?:async\s+)?def\s+(test_\w+)\s*\(|^\s*void\s+(test_\w+)\s*\(|^\s*TEST(?:_F|_P)?\s*\(\s*(\w+)\s*,\s*(\w+)\s*\)', re.M)
COMMENT = re.compile(r'^\s*(#|//|/\*|\*|@|"""|\'\'\')')


NOT_DONE = re.compile(r'\bnot (?:be )?(?:implemented|tested|testable|applicable)\b|\bnot possible to test\b|\bno test\b|\bcannot be tested\b', re.I)
QUOTED = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//.*|/\*.*?\*/')


def _last_line(lines, start):
    """The line on which the test that begins at start ends: by indentation in Python, by braces in C and C++."""
    if lines[start].lstrip().startswith(('def ', 'async ')):
        margin = len(lines[start]) - len(lines[start].lstrip())
        for number in range(start + 1, len(lines)):
            text = lines[number]
            if text.strip() and len(text) - len(text.lstrip()) <= margin and text.strip()[0] != ')':
                return number - 1
        return len(lines) - 1
    depth, opened = 0, False
    for number in range(start, len(lines)):
        code = QUOTED.sub('', lines[number])
        opened, depth = opened or '{' in code, depth + code.count('{') - code.count('}')
        if opened and depth <= 0:
            return number
    return len(lines) - 1


def linked_tests(content, identifiers):
    """{identifier: [test names]} for test functions that mention a rule identifier in their body or in the comments
    directly above them. A note that a rule is not tested links nothing. GoogleTest names are Suite.Name, as Tracefold reports them."""
    lines = content.splitlines()
    starts = []
    for number, line in enumerate(lines):
        match = TEST_START.match(line)
        if match:
            starts.append((number, match.group(1) or match.group(2) or f'{match.group(3)}.{match.group(4)}'))
    found = {}
    if not starts:
        return found
    wanted = {i.upper(): i for i in identifiers}
    pattern = re.compile(r'(?<![\w-])(' + '|'.join(re.escape(i) for i in sorted(wanted, key=len, reverse=True)) + r')(?![\w-])', re.I) if wanted else None
    if pattern is None:
        return found
    ends = {}
    for number, line in enumerate(lines):
        for match in pattern.finditer(line) if not NOT_DONE.search(line) else ():
            owner = None
            following = next((s for s in starts if s[0] >= number), None)
            if following and all(COMMENT.match(l) or not l.strip() for l in lines[number + 1:following[0]]) and (COMMENT.match(line) or following[0] == number):
                owner = following[1]
            else:
                before = [s for s in starts if s[0] <= number]
                if before and before[-1][0] not in ends:
                    ends[before[-1][0]] = _last_line(lines, before[-1][0])
                owner = before[-1][1] if before and number <= ends[before[-1][0]] else None
            if owner:
                names = found.setdefault(wanted[match.group(1).upper()], [])
                if owner not in names:
                    names.append(owner)
    return found


# ------------------------------------------------------------------ storage and API

class Upload(BaseModel):
    repo: str = Field(min_length=1, max_length=300)
    name: str = Field(min_length=1, max_length=255)
    content_base64: str = Field(min_length=4, max_length=21_000_000)


class Rule(BaseModel):
    id: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9_.\-#]{0,39}$')
    text: str = Field(min_length=1, max_length=2000)
    location: str = Field(default='added by hand', max_length=120)
    status: str = Field(pattern=r'^(proposed|accepted|rejected)$')
    origin: str = Field(default='manual', pattern=r'^(identifier|obligation|manual|model)$')


class Review(BaseModel):
    token: str
    rules: list[Rule] = Field(max_length=MAX_RULES)


class RequirementStore:
    def __init__(self, engine):
        self.engine = engine
        metadata = MetaData()
        self.documents = Table('requirement_docs', metadata, Column('id', String, primary_key=True), Column('repo', String),
                               Column('payload', JSON), Column('token', String))
        metadata.create_all(engine)

    def _public(self, row, with_text=False):
        payload = dict(row.payload)
        if not with_text:
            payload.pop('segments', None)
            payload.pop('pictures', None)
        return {'id': row.id, 'repo': row.repo, 'token': row.token, **payload}

    def list(self, repo):
        with self.engine.connect() as connection:
            rows = connection.execute(select(self.documents).where(self.documents.c.repo == repo)).all()
        return sorted((self._public(r) for r in rows), key=lambda d: d['uploaded_at'])

    def get(self, document_id, with_text=False):
        with self.engine.connect() as connection:
            row = connection.execute(select(self.documents).where(self.documents.c.id == document_id)).first()
        if row is None:
            raise HTTPException(404, 'This requirements document was not found. It may have been removed.')
        return self._public(row, with_text)

    def upload(self, request):
        try:
            data = base64.b64decode(request.content_base64, validate=True)
        except ValueError as failure:
            raise HTTPException(422, 'The file could not be read from the upload.') from failure
        name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', request.name).strip() or 'document'
        digest = hashlib.sha256(data).hexdigest()
        if any(d['sha256'] == digest for d in self.list(request.repo)):
            raise HTTPException(409, 'This document is already uploaded for this project.')
        try:
            kind, segments = extract(name, data)
            found, notes = pictures(name, data)
            if not segments and not found:
                raise DocumentError('No text and no pictures were found in the document.')
        except DocumentError as failure:
            raise HTTPException(422, str(failure)) from failure
        rules = find_rules(segments)
        document_id = uuid4().hex
        payload = {'name': name, 'kind': kind, 'size': len(data), 'sha256': digest, 'uploaded_at': now(), 'reviewed_at': None,
                   'segment_count': len(segments), 'segments': segments, 'rules': rules, 'pictures': found, 'picture_count': len(found), 'pictures_read': False, 'notes': notes, 'ai': None,
                   'found_by': 'identifiers' if rules and rules[0]['origin'] == 'identifier' else 'obligation sentences' if rules else 'none'}
        with self.engine.begin() as connection:
            connection.execute(self.documents.insert().values(id=document_id, repo=request.repo, payload=payload, token=uuid4().hex))
        return self.get(document_id)

    def review(self, document_id, request):
        ids = [rule.id.upper() for rule in request.rules]
        if len(set(ids)) != len(ids):
            raise HTTPException(422, 'Each rule needs its own identifier; two rules use the same one.')
        with self.engine.begin() as connection:
            row = connection.execute(select(self.documents).where(self.documents.c.id == document_id)).first()
            if row is None:
                raise HTTPException(404, 'This requirements document was not found. It may have been removed.')
            changed = connection.execute(update(self.documents).where(self.documents.c.id == document_id, self.documents.c.token == request.token).values(
                payload={**row.payload, 'rules': [rule.model_dump() for rule in request.rules], 'reviewed_at': now()}, token=uuid4().hex))
            if changed.rowcount != 1:
                raise HTTPException(409, 'These rules were changed in another window. Reload them before saving.')
        return self.get(document_id)

    def accepted(self, repo):
        """Accepted rules of a project: what its tests are written against."""
        return tuple({'id': r['id'], 'text': r['text'], 'document': d['name'], 'location': r['location']} for d in self.list(repo) for r in d['rules'] if r['status'] == 'accepted')

    def read_with_ai(self, document_id):
        """Pictures become text, then rules in free prose are proposed. Everything already decided stays as it is."""
        import model_settings
        import system_file_ai as ai
        if not model_settings.reachable():
            raise HTTPException(503, 'The company AI server is not reachable. The rules found so far can be used; run this step when the server is back.')
        document = self.get(document_id, with_text=True)
        segments, notes, read = list(document['segments']), list(document.get('notes') or []), document.get('pictures_read')
        try:
            if document.get('pictures') and not read:
                model = ai.ocr_model()
                if model:
                    for picture in document['pictures']:
                        segments += [{'location': picture['location'] + ' (read by AI)', 'text': line} for line in ai.read_picture(model, picture['data'])]
                    read = True
                else:
                    notes.append('No model that reads pictures is installed on the AI server')
            proposed, refused = ai.propose(segments)
        except (ProviderError, ValueError) as failure:
            raise HTTPException(502, str(failure)[:500]) from failure
        with self.engine.begin() as connection:
            row = connection.execute(select(self.documents).where(self.documents.c.id == document_id)).first()
            if row is None:
                raise HTTPException(404, 'This document was removed while it was being read.')
            rules = list(row.payload['rules'])
            known, used = [ai.squeeze(r['text']) for r in rules], {r['id'].upper() for r in rules}
            number, added = 1, 0
            for item in proposed:
                if any(k and (k in item['quote'] or item['quote'] in k or k == ai.squeeze(item['text'])) for k in known) or len(rules) >= MAX_RULES:
                    continue
                while f'SYS-A{number}' in used:
                    number += 1
                used.add(f'SYS-A{number}')
                rules.append({'id': f'SYS-A{number}', 'text': item['text'], 'location': item['location'][:120], 'status': 'proposed', 'origin': 'model'})
                added += 1
            connection.execute(update(self.documents).where(self.documents.c.id == document_id).values(token=uuid4().hex, payload={
                **row.payload, 'rules': rules, 'segments': segments, 'pictures_read': bool(read), 'notes': list(dict.fromkeys(notes)),
                'ai': {'at': now(), 'added': added, 'refused': refused}}))
        return self.get(document_id)

    def remove(self, document_id):
        document = self.get(document_id)
        with self.engine.begin() as connection:
            connection.execute(delete(self.documents).where(self.documents.c.id == document_id))
        return {'deleted': document_id, 'repo': document['repo']}

    def remove_project(self, repo):
        with self.engine.begin() as connection:
            connection.execute(delete(self.documents).where(self.documents.c.repo == repo))

    def trace(self, repo, service):
        """Every accepted rule with the approved tests that name it and their latest result."""
        accepted = [(document, rule) for document in self.list(repo) for rule in document['rules'] if rule['status'] == 'accepted']
        identifiers = [rule['id'] for _, rule in accepted]
        links, why = {i: [] for i in identifiers}, {}  # why a rule has no test, as the newest approved check found
        if identifiers:
            latest = {}
            for profile in service.list(repo):
                for run in profile.get('runs', []):
                    for test in run.get('tests', []):
                        stamp = run.get('completed_at') or ''
                        if test.get('id') and stamp >= latest.get(test['id'], ('', None))[0]:
                            latest[test['id']] = (stamp, test.get('status'), (test.get('detail') or '')[:600])
            for suite in service.list_suites(repo):
                if suite['state'] != 'approved':
                    continue
                why.update({r['id']: r['reason'] for r in (suite.get('metadata', {}).get('untested') or {}).get('rules', [])})
                described = {s.get('name'): s.get('description', '') for s in suite.get('metadata', {}).get('scenarios', []) if isinstance(s, dict)}
                for f in suite.get('files', []):
                    named = linked_tests(f['content'], identifiers)
                    for test_name, description in described.items():
                        for identifier in identifiers:
                            if test_name and re.search(r'(?<![\w-])' + re.escape(identifier) + r'(?![\w-])', description or '', re.I) \
                                    and re.search(r'\b' + re.escape(test_name.split('.')[-1]) + r'\b', f['content']):
                                named.setdefault(identifier, [])
                                if test_name not in named[identifier]:
                                    named[identifier].append(test_name)
                    for identifier, names in named.items():
                        for name in names:
                            test_id = next((t for t in latest if t.endswith(f['path'] + '::' + name)), None)
                            links[identifier].append({'suite_id': suite['id'], 'path': f['path'], 'test': name,
                                                      'status': latest[test_id][1] if test_id else 'not run',
                                                      'detail': latest[test_id][2] if test_id and latest[test_id][1] in ('failed', 'error') else ''})
        rows = []
        for document, rule in accepted:
            tests = links.get(rule['id'], [])
            statuses = {t['status'] for t in tests}
            state = 'no test' if not tests else 'failing' if statuses & {'failed', 'error'} else 'not run' if statuses <= {'not run', 'skipped', 'not_run'} \
                else 'passing' if statuses <= {'passed'} else 'partly run'
            rows.append({'id': rule['id'], 'text': rule['text'], 'document': document['name'], 'location': rule['location'], 'tests': tests, 'state': state,
                         'why': why.get(rule['id'], '') if state == 'no test' else ''})
        counts = {state: sum(r['state'] == state for r in rows) for state in ('passing', 'failing', 'partly run', 'not run', 'no test')}
        return {'repo': repo, 'rules': rows, 'counts': counts, 'accepted': len(rows),
                'linking': 'A test counts for a rule when it names the rule identifier in its code, the comments above it, or its scenario description.'}


def create_requirements_router(store, connected, service):
    router = APIRouter(prefix='/api/requirements')

    @router.get('')
    def documents(repo: str):
        connected(repo)
        return store.list(repo)

    @router.post('')
    def upload(request: Upload):
        connected(request.repo)
        return store.upload(request)

    @router.get('/trace')
    def trace(repo: str):
        connected(repo)
        return store.trace(repo, service)

    @router.post('/{document_id}/read')
    def read_with_ai(document_id: str):
        connected(store.get(document_id)['repo'])
        return store.read_with_ai(document_id)

    @router.get('/{document_id}')
    def document(document_id: str):
        item = store.get(document_id)
        connected(item['repo'])
        return item

    @router.put('/{document_id}')
    def review(document_id: str, request: Review):
        connected(store.get(document_id)['repo'])
        return store.review(document_id, request)

    @router.delete('/{document_id}')
    def remove(document_id: str):
        connected(store.get(document_id)['repo'])
        return store.remove(document_id)

    return router
