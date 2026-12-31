import unittest
from holo_learning import canonical_url, record, matching, render, fetch_public_article

URL = "https://hololive.hololivepro.com/news/123/"
NAMES = ("兎田ぺこら", "宝鐘マリン")
BODY = "2024年に兎田ぺこらと宝鐘マリンがマイクラのコラボ企画を開催したことを紹介するテスト用記事です。"

class LearningTests(unittest.TestCase):
    def make(self, **kwargs):
        return record(**dict(dict(url=URL,title="テスト記事",body=BODY,kind="article",members=NAMES),**kwargs))
    def test_reject(self):
        for u in ("http://hololivepro.com/news/a", "https://hololivepro.com.evil.org/a",
                  "https://evil.org/a", "https://user@hololivepro.com/a",
                  "https://hololivepro.com:8080/a", "https://127.0.0.1/a"):
            self.assertFalse(canonical_url(u))
            self.assertEqual(fetch_public_article(u), ("", ""))
    def test_dedup(self):
        self.assertEqual(self.make().source_hash,self.make(url=URL+"?utm_source=x#abc").source_hash)
        self.assertEqual(canonical_url("https://twitter.com/ABC/status/12?s=20"),
                         "https://x.com/abc/status/12")
    def test_video(self):
        self.assertEqual(canonical_url("https://youtu.be/abcdefghijk?t=30"),
                         "https://www.youtube.com/watch?v=abcdefghijk")
    def test_metadata(self):
        self.assertEqual(self.make(body="テスト記事").rank,0)
        self.assertFalse(matching("マイクラのコラボ",NAMES,[self.make(kind="snippet")]))
    def test_matching(self):
        self.assertEqual(len(matching("2024年のマイクラコラボ",NAMES,[self.make()])),1)
        for q in ("2023年のマイクラコラボ","今日のマイクラコラボ","GTAコラボ","名場面"):
            self.assertFalse(matching(q,NAMES,[self.make()]))
        self.assertFalse(matching("マイクラコラボ",NAMES,[self.make(members=NAMES[:1])]))
    def test_citation(self):
        self.assertIn(canonical_url(URL),render([self.make()]))
    def test_source_date_not_event_date(self):
        self.assertFalse(matching("2025年のコラボ",NAMES,[self.make(source_date="2025-01-01")]))
    def test_not_article(self):
        self.assertIsNone(self.make(url="https://x.com/test/status/123"))
    def test_no_members(self):
        self.assertIsNone(self.make(members=()))
    def test_no_redirect(self):
        class Response:
            status_code = 302
            def __enter__(self): return self
            def __exit__(self,*args): pass
        def get(url,**kwargs):
            self.assertFalse(kwargs["allow_redirects"])
            self.assertTrue(kwargs["stream"])
            return Response()
        self.assertEqual(fetch_public_article(URL,get),("",""))

if __name__ == "__main__":
    unittest.main()
