import ast
import json
import unittest
from pathlib import Path
import holo_quality as hq

ROOT = Path(__file__).resolve().parent

class QualityTests(unittest.TestCase):
    def test_aliases(self):
        mapping = {"さくらみこ":["みこち"], "星街すいせい":["すいちゃん"]}
        self.assertEqual(hq.canonical_names("みこちとさくらみこ、すいちゃん", mapping),
                         ["さくらみこ", "星街すいせい"])
    def test_ambiguous(self):
        self.assertEqual(hq.canonical_names("あだ名", {"A":["あだ名"],"B":["あだ名"]}), [])
    def test_group(self):
        self.assertEqual(hq.expand_groups("みこめっとの関係"), ["さくらみこ", "星街すいせい"])
    def test_ranking(self):
        x = hq.Evidence("fan","みこちのファン用語","35Pについて","wiki",members=("さくらみこ",))
        y = hq.Evidence("news","関係ない記事","無関係","official")
        result = hq.select_evidence("みこちのファン用語",[y,x],["さくらみこ"])
        self.assertIn("35P",result)
        self.assertNotIn("関係ない記事",result)
    def test_context_budget(self):
        context = hq.ranked_context("新衣装", "【無関係】"+ "あ"*4000+"\n【新衣装】発表", 250)
        self.assertIn("新衣装",context)
        self.assertLessEqual(len(context),250)
    def test_stream_metadata_not_fact(self):
        item={"id":"abcdefghijk","title":"テスト配信","channel":{"name":"A"},"mentions":[{"name":"B"}]}
        e=hq.stream_evidence(item,lambda n:n)
        self.assertEqual(e.members,("A","B"))
        self.assertIn("共演は未確認",e.body)
        self.assertIn("実際の場面・発言は未確認",e.body)
    def test_invalid_url(self):
        self.assertFalse(hq.official_news_url("https://hololive.hololivepro.com.example.com/news/a"))
        self.assertFalse(hq.public_url("file:///etc/passwd"))
    def test_official_url(self):
        self.assertTrue(hq.official_news_url("https://hololive.hololivepro.com/news/example"))
    def test_duplicate_evidence(self):
        x=hq.Evidence("news","みこち","新衣装","official","https://example.com/a")
        result=hq.select_evidence("みこちの新衣装",[x,x])
        self.assertEqual(result.count("https://example.com/a"),1)
    def test_app_syntax_and_privacy_guards(self):
        src=(ROOT/"app.py").read_text(encoding="utf-8-sig")
        ast.parse(src)
        self.assertIn("MemvidEmbedding.user_uuid.is_(None)",src)
        self.assertIn("MemvidEmbedding.user_uuid == user_uuid",src)
        self.assertIn("session.query(UserTaughtKnowledge).filter_by(user_uuid=user_uuid)",src)
        self.assertIn("history, session=session)",src)
        self.assertIn("provider_override == 'gemini'",src)
        self.assertIn("provider_override == 'groq'",src)
    def test_question_count(self):
        q=json.loads((ROOT/"holo_eval_questions.json").read_text(encoding="utf-8"))
        self.assertEqual(len(q),100)
        self.assertEqual(len({x["id"] for x in q}),100)

if __name__ == "__main__":
    unittest.main()
