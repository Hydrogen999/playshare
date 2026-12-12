# Put in backend/tests/ and run from the backend folder:  python tests/test_media_plan.py
import importlib.util, os, sys
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
spec = importlib.util.spec_from_file_location('media', os.path.join(ROOT, 'app', 'services', 'media.py'))
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

n = 0
def ok(c, label):
    global n
    print(('PASS ' if c else 'FAIL ') + label)
    if not c: sys.exit(1)
    n += 1

MB = 1024 * 1024
ok(m.plan_media_response(500 * 1024, None) == ('whole',), 'small photo -> sent whole')
ok(m.plan_media_response(30 * MB, None) == ('stream',), 'big video with no Range -> streamed in pieces, never loaded whole')
ok(m.plan_media_response(30 * MB, 'bytes=0-') == ('partial', 0, MB - 1), 'player asks for "from 0 to the end" -> only the first 1 MB is read')
ok(m.plan_media_response(30 * MB, 'bytes=5000000-') == ('partial', 5000000, 5000000 + MB - 1), 'seeking to the middle reads only 1 MB there')
ok(m.plan_media_response(30 * MB, 'bytes=100-199') == ('partial', 100, 199), 'a small range is served exactly')
ok(m.plan_media_response(30 * MB, f'bytes={30 * MB - 500000}-') == ('partial', 30 * MB - 500000, 30 * MB - 1), 'last piece stops at the end of the file')
ok(m.plan_media_response(10, 'bytes=50-60') in (('whole',),), 'a bad range on a tiny file falls back to the whole file')
ok(m.plan_media_response(30 * MB, 'bytes=-1000') == ('partial', 30 * MB - 1000, 30 * MB - 1), 'last-N-bytes requests work (some players ask for the file end first)')
ok(all(m.plan_media_response(30 * MB, f'bytes={a}-')[2] - a + 1 <= MB for a in range(0, 30 * MB, 3 * MB)), 'no single read is ever bigger than 1 MB')
print(f'\nALL {n} CHECKS PASSED')
