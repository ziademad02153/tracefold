"""Requirement documents: reading Word/Excel/PDF/text, finding rules, review, and linking approved tests to rules."""
import base64
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import create_engine

from execution_core.contracts import Snapshot
from execution_core.service import ExecutionService
from requirements_store import DocumentError, RequirementStore, Review, Rule, Upload, extract, find_rules, linked_tests
from tests.test_repository_suites import SuiteContractProvider

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'


def docx(paragraphs, table=()):
    body = ''.join(f'<w:p><w:r><w:t>{p}</w:t></w:r></w:p>' for p in paragraphs)
    if table:
        rows = ''.join('<w:tr>' + ''.join(f'<w:tc><w:p><w:r><w:t>{c}</w:t></w:r></w:p></w:tc>' for c in row) + '</w:tr>' for row in table)
        body += f'<w:tbl>{rows}</w:tbl>'
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr('word/document.xml', f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>')
    return data.getvalue()


def xlsx(rows):
    strings = sorted({c for row in rows for c in row})
    index = {s: i for i, s in enumerate(strings)}
    ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    sheet = ''.join(f'<row r="{n}">' + ''.join(f'<c t="s"><v>{index[c]}</v></c>' for c in row) + '</row>' for n, row in enumerate(rows, start=1))
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr('xl/sharedStrings.xml', f'<sst xmlns="{ns}">' + ''.join(f'<si><t>{s}</t></si>' for s in strings) + '</sst>')
        archive.writestr('xl/workbook.xml', f'<workbook xmlns="{ns}"><sheets><sheet name="Rules" sheetId="1"/></sheets></workbook>')
        archive.writestr('xl/worksheets/sheet1.xml', f'<worksheet xmlns="{ns}"><sheetData>{sheet}</sheetData></worksheet>')
    return data.getvalue()


def pdf(lines):
    """A one-page PDF with plain Helvetica text, built by hand."""
    stream = 'BT /F1 12 Tf 72 720 Td ' + ' '.join(f'({line}) Tj 0 -16 Td' for line in lines) + ' ET'
    objects = ['<< /Type /Catalog /Pages 2 0 R >>', '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
               '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>',
               f'<< /Length {len(stream)} >>\nstream\n{stream}\nendstream', '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    out, offsets = '%PDF-1.4\n', []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f'{number} 0 obj\n{body}\nendobj\n'
    xref = len(out)
    out += f'xref\n0 {len(objects) + 1}\n0000000000 65535 f \n' + ''.join(f'{o:010d} 00000 n \n' for o in offsets)
    out += f'trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'
    return out.encode('latin-1')


class ExtractionTests(unittest.TestCase):
    def test_word_paragraphs_and_tables_keep_identifiers(self):
        kind, segments = extract('spec.docx', docx(['Washer controller', 'REQ-1 The door shall stay locked while the drum turns.'],
                                                   [('ID', 'Requirement'), ('REQ-2', 'The heater must stop above 95 C.')]))
        rules = find_rules(segments)
        self.assertEqual(kind, 'Word')
        self.assertEqual([(r['id'], r['text']) for r in rules],
                         [('REQ-1', 'The door shall stay locked while the drum turns.'), ('REQ-2', 'The heater must stop above 95 C.')])
        self.assertEqual(rules[1]['location'], 'table row 2')

    def test_excel_rows(self):
        kind, segments = extract('rules.xlsx', xlsx([('ID', 'Rule'), ('SRS-3.1', 'The fan shall start at 40 C.'), ('SRS-3.2', 'Fan stops at 30 C.')]))
        self.assertEqual(kind, 'Excel')
        self.assertEqual([r['id'] for r in find_rules(segments)], ['SRS-3.1', 'SRS-3.2'])
        self.assertTrue(segments[1]['location'].startswith('Rules row'))

    def test_pdf_lines_and_continuations(self):
        kind, segments = extract('spec.pdf', pdf(['FR-01 The pump shall stop when the tank', 'level sensor reports empty.', 'FR-02 The alarm must sound.']))
        self.assertEqual(kind, 'PDF')
        self.assertEqual([(r['id'], r['text']) for r in find_rules(segments)],
                         [('FR-01', 'The pump shall stop when the tank level sensor reports empty.'), ('FR-02', 'The alarm must sound.')])

    def test_obligations_are_found_when_there_are_no_identifiers_including_arabic(self):
        _, segments = extract('notes.txt', 'Overview of the oven.\nThe oven shall turn off after 2 hours. It has a light.\nيجب أن يتوقف الفرن عند فتح الباب.\n'.encode())
        self.assertEqual([(r['id'], r['text']) for r in find_rules(segments)],
                         [('REQ-1', 'The oven shall turn off after 2 hours.'), ('REQ-2', 'يجب أن يتوقف الفرن عند فتح الباب.')])

    def test_unreadable_and_unsupported_files_are_explained(self):
        for name, data in (('old.doc', b'x'), ('broken.docx', b'not a zip'), ('empty.txt', b'  \n'), ('huge.txt', b'x' * 15_000_001)):
            with self.assertRaises(DocumentError):
                extract(name, data)
        bomb = io.BytesIO()
        with zipfile.ZipFile(bomb, 'w') as archive:
            archive.writestr('word/document.xml', '<!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>')
        with self.assertRaises(DocumentError):
            extract('entity.docx', bomb.getvalue())


class LinkingTests(unittest.TestCase):
    def test_tests_name_rules_in_comments_above_or_in_their_body(self):
        unity = ('#include "unity.h"\n// REQ-1: door stays locked\nvoid test_door_locked(void) {\n  TEST_ASSERT_TRUE(locked());\n}\n'
                 'void test_heater(void) {\n  /* checks REQ-2 */\n  TEST_ASSERT_FALSE(heating());\n}\n')
        self.assertEqual(linked_tests(unity, ['REQ-1', 'REQ-2', 'REQ-3']), {'REQ-1': ['test_door_locked'], 'REQ-2': ['test_heater']})
        gtest = 'TEST(Fan, StartsAt40) {  // SRS-3.1\n  EXPECT_TRUE(on());\n}\n'
        self.assertEqual(linked_tests(gtest, ['SRS-3.1']), {'SRS-3.1': ['Fan.StartsAt40']})
        python = 'def test_pump_stops():\n    """FR-01"""\n    assert stop()\n'
        self.assertEqual(linked_tests(python, ['FR-01', 'FR-010']), {'FR-01': ['test_pump_stops']})


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.engine = create_engine('sqlite:///' + str(Path(self.temp.name) / 'store.db'))
        self.store = RequirementStore(self.engine)
        self.provider = SuiteContractProvider()
        self.provider.failing = False
        source = Snapshot('owner/repo', 'a' * 40, Path(self.temp.name), 'hash', 1)
        self.service = ExecutionService(self.engine, {self.provider.id: self.provider}, lambda repo, ref: source)

    def tearDown(self):
        self.engine.dispose()
        self.temp.cleanup()

    def upload(self, text):
        return self.store.upload(Upload(repo='owner/repo', name='spec.txt', content_base64=base64.b64encode(text.encode()).decode()))

    def test_review_requires_the_current_version_and_unique_identifiers(self):
        document = self.upload('REQ-1 The total shall be 80.\nREQ-2 The screen must show it.\n')
        self.assertNotIn('segments', document)
        rules = [Rule(**{**r, 'status': 'accepted'}) for r in document['rules']]
        saved = self.store.review(document['id'], Review(token=document['token'], rules=rules))
        self.assertEqual({r['status'] for r in saved['rules']}, {'accepted'})
        with self.assertRaises(HTTPException) as stale:
            self.store.review(document['id'], Review(token=document['token'], rules=rules))
        self.assertEqual(stale.exception.status_code, 409)
        with self.assertRaises(HTTPException):
            self.store.review(document['id'], Review(token=saved['token'], rules=rules + [rules[0]]))
        with self.assertRaises(HTTPException) as again:
            self.upload('REQ-1 The total shall be 80.\nREQ-2 The screen must show it.\n')
        self.assertEqual(again.exception.status_code, 409)

    def test_trace_links_approved_tests_with_their_latest_result(self):
        document = self.upload('REQ-1 The total shall be 80.\nREQ-2 The screen must show it.\nREQ-3 Proposed only.\n')
        rules = [Rule(**{**r, 'status': 'accepted' if r['id'] != 'REQ-3' else 'proposed'}) for r in document['rules']]
        self.store.review(document['id'], Review(token=document['token'], rules=rules))
        profile = self.service.create('owner/repo', 'main', self.provider.id, {'device_suite': 'screen'})
        self.service.prepare(profile['id'], profile['profile_hash'])
        self.provider.generate_suite = lambda *args: {'files': [{'path': 'generated', 'content': '// REQ-1\nvoid test_total(void) {}\n'}], 'metadata': {}}
        self.provider.execute_suite = lambda *args: {'exit_code': 0, 'collected': ['generated::test_total'],
                                                     'tests': [{'id': 'generated::test_total', 'status': 'passed', 'origin': 'generated'}]}
        suite = self.service.generate_suite(profile['id'], profile['profile_hash'], {'selection': ['screen'], 'intent': 'Total is 80'})
        self.assertEqual(self.store.trace('owner/repo', self.service)['rules'][0]['state'], 'no test')  # a draft does not count
        suite = self.service.approve_suite(suite['id'], suite['suite_hash'])
        self.assertEqual(self.store.trace('owner/repo', self.service)['rules'][0]['tests'][0]['status'], 'not run')
        self.service.run(profile['id'], profile['profile_hash'], suite['id'], suite['suite_hash'])
        trace = self.store.trace('owner/repo', self.service)
        self.assertEqual([(r['id'], r['state']) for r in trace['rules']], [('REQ-1', 'passing'), ('REQ-2', 'no test')])
        self.assertEqual(trace['counts']['passing'], 1)
        self.store.remove_project('owner/repo')
        self.assertEqual(self.store.list('owner/repo'), [])


if __name__ == '__main__':
    unittest.main()
