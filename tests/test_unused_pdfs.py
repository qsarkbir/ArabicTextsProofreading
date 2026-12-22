"""PDFs left in files/ after a source is replaced: what is deleted, when, and what is kept."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from proofreader import server, store
from tests.test_regressions import Request

OLD = f"source-{'a' * 32}.pdf"


class UnusedPdfTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        root = patch.object(store, 'ROOT', Path(self.temp.name))
        root.start()
        self.addCleanup(root.stop)
        for d in (store._cache, server.DRAFTS, server.PDF_JOBS, server.PDF_INFO, server.PDF_MISMATCH):
            d.clear()
            self.addCleanup(d.clear)
        self.slug = store.create({'uri': 'fixture', 'text': 'alpha PageV01P001\n', 'meta': {}})['slug']

    def names(self):
        return {p.name for p in (Path(self.temp.name) / self.slug / 'files').iterdir()}

    def put(self, name, data=b'%PDF-x'):
        store.file_path(self.slug, name).write_bytes(data)

    def source(self, src):
        p = store.load(self.slug)
        p['source'] = src
        store.save_project(self.slug, p)

    def ia(self, **extra):
        self.source({'type': 'ia', 'id': 'book', 'revision': 'one', 'pages': [{'label': '0', 'service': 's', 'w': 1, 'h': 1}], **extra})

    def upload(self):
        return server.set_pdf(Request(data=b'%PDF-new', headers={'X-Page-Count': '1'}), self.slug)['draft']

    def confirm(self, draft):
        return server.set_mapping(Request({'source': draft['revision'], 'over': draft['over'], 'offset': 0}), self.slug)

    def test_confirming_deletes_the_previous_pdf_only_after_saving(self):
        self.put(OLD)
        self.source({'type': 'pdf', 'file': OLD, 'revision': 'r', 'count': 1})
        draft = self.upload()
        self.assertEqual(draft['replaces'], [{'name': OLD, 'size': 6}])
        self.assertEqual(self.names(), {OLD, draft['file']})
        with patch.object(store, '_write_json', side_effect=OSError('disk full')), self.assertRaises(OSError):
            self.confirm(draft)
        self.assertEqual(self.names(), {OLD, draft['file']})
        self.confirm(draft)
        self.assertEqual(self.names(), {draft['file']})

    def test_confirming_deletes_unconfirmed_uploads_but_not_older_leftovers_or_foreign_files(self):
        self.put(OLD)
        self.put('my-notes.pdf')
        self.upload()
        draft = self.upload()
        self.confirm(draft)
        self.assertEqual(self.names(), {OLD, 'my-notes.pdf', draft['file']})
        self.assertEqual([f['name'] for f in server.unused_pdfs(Request())], [OLD])

    def test_changing_only_the_mapping_deletes_nothing(self):
        self.put('ia-one.pdf')
        self.ia()
        waiting = self.upload()
        server.set_mapping(Request({'offset': 1}), self.slug)
        self.assertEqual(self.names(), {'ia-one.pdf', waiting['file']})

    def test_detached_ia_pdf_is_kept_until_the_source_is_replaced(self):
        self.put('ia-one.pdf')
        self.ia(pdf_file='ia-one.pdf')
        server.ia_pdf_detach(Request(), self.slug)
        store.sweep_all_uploads()
        self.assertEqual(self.names(), {'ia-one.pdf'})
        self.assertEqual(server.unused_pdfs(Request()), [])
        draft = self.upload()
        self.assertEqual([f['name'] for f in draft['replaces']], ['ia-one.pdf'])
        self.confirm(draft)
        self.assertEqual(self.names(), {draft['file']})

    def test_startup_removes_only_unconfirmed_uploads(self):
        used = self.upload()
        self.confirm(used)
        self.put(OLD)
        self.upload()
        server.DRAFTS.clear()  # as after a restart
        store.sweep_all_uploads()
        self.assertEqual(self.names(), {OLD, used['file']})

    def test_sweeps_touch_only_names_this_app_gives(self):
        mine = ['upload-notes.pdf', f"upload-{'A' * 32}.pdf", f"upload-{'a' * 31}.pdf", f"upload-{'a' * 32}.pdf.pdf"]
        for name in mine:
            self.put(name)
        store.sweep_all_uploads()
        draft = self.upload()
        self.confirm(draft)
        self.assertEqual(self.names(), {*mine, draft['file']})
        self.assertEqual(server.unused_pdfs(Request()), [])

    def test_a_save_that_overlaps_a_replacement_keeps_the_new_source(self):
        self.put(OLD)
        self.source({'type': 'pdf', 'file': OLD, 'revision': 'r', 'count': 1})
        draft = self.upload()
        replacing = threading.Thread(target=self.confirm, args=(draft,))
        write, waited = store._write_json, []

        def slow(path, data):
            if not waited:  # bibliography has read the old setup and is about to write it: replace the source right now
                waited.append(True)
                replacing.start()
                replacing.join(0.3)
                self.assertTrue(replacing.is_alive())
            write(path, data)
        with patch.object(store, '_write_json', slow):
            server.save_bibliography(Request({'title': 'T', 'author': 'A'}), self.slug)
            replacing.join(10)
        p = store.load(self.slug)
        self.assertEqual((p['title'], p['source']['file']), ('T', draft['file']))
        server.DRAFTS.clear()
        store.sweep_all_uploads()
        self.assertEqual(self.names(), {draft['file']})

    def test_a_pdf_saved_after_the_choice_is_not_deleted_until_it_was_shown(self):
        self.ia()
        draft = self.upload()
        self.assertEqual(draft['replaces'], [])
        self.put('ia-one.pdf')  # downloaded and attached in another tab
        server.ia_pdf_attach(Request({'revision': 'one', 'pages': 1}), self.slug)
        with self.assertRaises(server.ApiError) as cm:
            self.confirm(draft)
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual((store.load(self.slug)['source']['type'], self.names()), ('ia', {'ia-one.pdf', draft['file']}))
        with patch.object(server, 'project_view', side_effect=OSError('lost')), self.assertRaises(OSError):
            server.review_draft(Request({'draft': draft['revision']}), self.slug)
        for shown in (draft, {'revision': draft['revision'], 'over': None}):  # the new list never reached the screen
            with self.assertRaises(server.ApiError):
                self.confirm(shown)
        self.assertIn('ia-one.pdf', self.names())
        again = server.review_draft(Request({'draft': draft['revision']}), self.slug)['draft']
        self.assertEqual([f['name'] for f in again['replaces']], ['ia-one.pdf'])
        self.confirm(again)
        self.assertEqual(self.names(), {draft['file']})

    def test_a_refused_attach_or_mapping_writes_nothing(self):
        self.put('ia-one.pdf')
        self.ia()
        before = store.load(self.slug)
        for call in (lambda: server.ia_pdf_attach(Request({'revision': 'old', 'pages': 1}), self.slug),
                     lambda: server.set_mapping(Request({'source': 'unknown'}), self.slug)):
            with self.assertRaises(server.ApiError):
                call()
        self.assertEqual(store.load(self.slug), before)

    def test_startup_leaves_an_unreadable_project_alone(self):
        name = self.upload()['file']
        (Path(self.temp.name) / self.slug / 'project.json').write_text('{broken', encoding='utf-8')
        store.sweep_all_uploads()
        self.assertEqual(self.names(), {name})

    def test_a_missing_upload_is_refused_and_the_source_is_kept(self):
        self.put(OLD)
        self.source({'type': 'pdf', 'file': OLD, 'revision': 'r', 'count': 1})
        draft = self.upload()
        store.file_path(self.slug, draft['file']).unlink()
        with self.assertRaises(server.ApiError) as cm:
            self.confirm(draft)
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual((store.load(self.slug)['source']['file'], self.names()), (OLD, {OLD}))

    def test_download_for_a_replaced_source_leaves_no_file(self):
        self.ia()
        job = server.PDF_JOBS[self.slug] = {'revision': 'one', 'state': 'running', 'bytes': 0, 'total': 1, 'error': '', 'file': ''}
        path = store.file_path(self.slug, 'ia-one.pdf')

        def download(url, target, limit, progress):
            self.confirm(self.upload())  # the source is replaced just before the last bytes are saved
            target.write_bytes(b'%PDF-ia')
        with patch.object(server.net, 'download', download):
            server.pdf_download(self.slug, 'one', {'size': 1}, 'u', path, job)
        self.assertFalse(path.exists())
        self.assertNotIn(self.slug, server.PDF_JOBS)

    def test_list_skips_running_downloads_and_waiting_uploads(self):
        self.ia()
        server.PDF_JOBS[self.slug] = {'revision': 'one', 'state': 'running'}
        self.upload()
        self.put(f"ia-one.pdf.{'b' * 32}.tmp")
        self.assertEqual(server.unused_pdfs(Request()), [])
        server.PDF_JOBS.clear()
        self.assertEqual(len(server.unused_pdfs(Request())), 1)

    def test_delete_rechecks_that_files_are_unused(self):
        self.put(OLD)
        self.put('source.pdf')
        self.put('my-notes.pdf')
        self.source({'type': 'pdf', 'file': 'source.pdf', 'revision': 'r', 'count': 1})
        files = [{'slug': self.slug, 'name': n} for n in (OLD, 'source.pdf', 'my-notes.pdf', '../project.json')] + [{'slug': 'gone', 'name': OLD}]
        self.assertEqual(server.delete_unused_pdfs(Request({'files': files})), {'deleted': 1, 'failed': 0})
        self.assertEqual(self.names(), {'source.pdf', 'my-notes.pdf'})
        with self.assertRaises(server.ApiError):
            server.delete_unused_pdfs(Request({'files': 'all'}))

    def test_a_file_open_elsewhere_is_reported_and_the_replacement_stands(self):
        self.put(OLD)
        self.source({'type': 'pdf', 'file': OLD, 'revision': 'r', 'count': 1})
        draft = self.upload()
        with patch.object(Path, 'unlink', side_effect=PermissionError), patch.object(store.time, 'sleep'), self.assertLogs('proofreader.store', 'WARNING'):
            self.confirm(draft)
            self.assertEqual(server.delete_unused_pdfs(Request({'files': [{'slug': self.slug, 'name': OLD}]})), {'deleted': 0, 'failed': 1})
        self.assertEqual(store.load(self.slug)['source']['file'], draft['file'])
        self.assertEqual([f['name'] for f in server.unused_pdfs(Request())], [OLD])


if __name__ == '__main__':
    unittest.main()
