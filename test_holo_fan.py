"""名前の認識・記事・wiki検索・固定カードのテスト (ネットワークとDBは使わない)"""
import unittest
from unittest import mock
import holo_learning as hl
import holo_quality as hq
import holo_scene as hs
import holo_wiki as hw

OFFICIAL = ["さくらみこ", "ときのそら", "大空スバル", "兎田ぺこら", "大神ミオ", "轟はじめ"]
KEYWORDS = {n: [n] for n in OFFICIAL}
KEYWORDS["さくらみこ"].append("みこち")
KEYWORDS.update({"みこクラ": ["みこクラ", "さくらみこ", "みこち"], "みこなま": ["みこなま", "さくらみこ", "みこち"],
                 "そらArt": ["そらArt", "ときのそら"], "ぺこら": ["ぺこら", "ぺこーら"], "ミオ": ["ミオ"], "はじめ": ["はじめ"]})
NICK = {"スバル": "大空スバル", "ぐら": "がうる・ぐら"}
PAGE = ('<table><tr><th style="x">誕生日</th><td>3月5日（みこのひ）</td></tr></table>'
        '<div class="title-3"><h5 id="content_1_1_1">あえんびえん <a href="e">編集</a></h5></div>'
        '<div id="b">阿鼻叫喚のこと。<br />漢字を<ruby><rb>徐</rb><rt>おもむろ</rt></ruby>に読み間違えた場面から広まった。<br /></div>'
        '<div class="title-3"><h5 id="content_1_1_2">別の口癖</h5></div><div>全く関係のない別の言葉についての説明がここに入る。</div>'
        '<div><h3 id="content_9">このページへのコメント</h3></div><div>利用者のコメント本文は読み込まない</div>')


class NameTests(unittest.TestCase):
    def names(self, text):
        return hq.canonical_names(text, hq.member_aliases(OFFICIAL, KEYWORDS, NICK))

    def test_shared_alias_belongs_to_member(self):
        for text, name in (("みこち", "さくらみこ"), ("さくらみこ", "さくらみこ"), ("ときのそら", "ときのそら"),
                           ("ぺこーら", "兎田ぺこら"), ("ミオの配信", "大神ミオ"), ("スバル", "大空スバル"),
                           ("はじめちゃん", "轟はじめ")):
            self.assertEqual(self.names(text), [name], text)

    def test_ordinary_words(self):
        for text in ("はじめまして", "このぐらいならいい", "ミオグロビン", "大空がきれい"):
            self.assertEqual(self.names(text), [], text)


class ArticleTests(unittest.TestCase):
    def test_parts(self):
        body = "所属の大空スバルさんがゲストを迎えて、これまでの思い出を楽しく語りました。"
        title, text, date = hq.article_parts("2025年11月15日 スバルの話",
            "スバルの話 2025年11月15日 " + body + " 関連記事 別の記事 コメントはお気軽にどうぞ")
        self.assertEqual((title, text, date), ("スバルの話", body, "2025-11-15"))
        self.assertEqual(hq.article_parts("・見出し", "・見出し")[1], "")

    def test_excerpt(self):
        body = "導入です。" + "関係のない文です。" * 30 + "寿司の話で盛り上がった。"
        out = hq.article_excerpt("寿司の話", body, 60)
        self.assertIn("寿司", out)
        self.assertLessEqual(len(out), 60)

    def test_fetch_keeps_final_slash_and_date(self):
        page = ("<article><header><time datetime='2026-04-05'>4月5日</time></header><p>" + "本文" * 30 + "</p></article>").encode()
        res = mock.MagicMock(status_code=200, headers={"Content-Type": "text/html"})
        res.__enter__.return_value = res
        res.iter_content.return_value = [page]
        get = mock.Mock(return_value=res)
        try:
            import bs4, requests  # noqa: F401
        except ImportError:
            self.skipTest("bs4 / requests なし")
        body, date = hl.fetch_public_article("https://hololive-tsuushin.com/holonews/vivi-11/", get)
        self.assertTrue(get.call_args[0][0].endswith("/vivi-11/"))
        self.assertEqual((body, date), ("本文" * 30, "2026-04-05"))


class SceneTests(unittest.TestCase):
    def test_no_false_card(self):
        for q in ("ホロライブのニュース", "みこちの誕生日教えて", "みこちのニュース", "secondlifeについて", "MVつくるよ",
                  "大空警察はもう終わったよ", "みこちは面白いよね", "マリンスポーツ好き？", "ガラス細工の作り方教えて"):
            self.assertIsNone(hs.direct_scene_reply(q), q)


class WikiTests(unittest.TestCase):
    def setUp(self):
        hw._cache.clear()

    def ask(self, q, fetch=lambda url: PAGE):
        return hw.context(q, "さくらみこ", ["さくらみこ", "みこち"], fetch=fetch)

    def test_url(self):
        self.assertEqual(hw.page_url("さくらみこ", "【語録】"),
            "https://seesaawiki.jp/hololivetv/d/%A4%B5%A4%AF%A4%E9%A4%DF%A4%B3%A1%DA%B8%EC%CF%BF%A1%DB")

    def test_answers(self):
        self.assertIn("3月5日", self.ask("みこちの誕生日教えて"))
        out = self.ask("みこちのあえんびえんって何？")
        self.assertIn("阿鼻叫喚", out)
        self.assertNotIn("別の口癖", out)
        self.assertNotIn("コメント本文", str(hw.parse(PAGE)))
        self.assertNotIn("おもむろ", out)

    def test_failure_and_cache(self):
        calls = []
        def fail(url):
            calls.append(url)
            raise OSError("HTTP 403")
        self.assertEqual(self.ask("みこちの語録教えて", fail), "")
        self.assertEqual(self.ask("みこちの語録教えて", fail), "")
        self.assertEqual(len(calls), 3)


if __name__ == "__main__":
    unittest.main()
