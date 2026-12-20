import json, os, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
import send_telegram as st
import handle_telegram_voice as hv

class Batch1Tests(unittest.TestCase):
    def test_button_labels_no_question_prefix_and_callbacks_safe(self):
        for fn in [st.focus_keyboard, st.job_keyboard, st.social_keyboard]:
            kb = fn('0123456789abcdef')
            for btn in kb['inline_keyboard'][0]:
                self.assertFalse(btn['text'].startswith('?'))
                self.assertLessEqual(len(btn['callback_data'].encode('utf-8')), 64)

    def test_normalize_result_strips_markdown(self):
        out = hv.normalize_result({'transcript':'x','intent':'read_status','reply_text':'## Hi **boss**\n\n\nok'})
        self.assertNotIn('##', out['reply_text'])
        self.assertNotIn('**', out['reply_text'])

    def test_get_file_rejects_oversize(self):
        class R:
            def __enter__(self): return self
            def __exit__(self,*a): return False
            def read(self,n=None): return b'{"result":{"file_path":"v.ogg","file_size":99999999}}'
        old = hv.urllib.request.urlopen
        hv.urllib.request.urlopen = lambda *a, **k: R()
        try:
            with tempfile.TemporaryDirectory() as td:
                dest = Path(td)/'v.ogg'
                self.assertFalse(hv.telegram_get_file('id', dest, max_bytes=1024))
                self.assertFalse(dest.exists())
        finally:
            hv.urllib.request.urlopen = old

if __name__ == '__main__':
    unittest.main()
