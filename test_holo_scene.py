import ast
import json
import unittest
from pathlib import Path
import holo_scene as hs

class SceneTests(unittest.TestCase):
    def test_catalog(self):
        rows=hs.load_catalog()
        self.assertEqual(len(rows),12)
        self.assertEqual(len({r["id"] for r in rows}),12)
    def test_micomet_appeal(self):
        out=hs.direct_scene_reply("みこめっとの魅力って何だと思う？")
        self.assertIn("2024-10-26",out)
        self.assertIn("Stellar Stellar",out)
        self.assertIn("公式レポート",out)
        self.assertIn("https://hololive.hololivepro.com/events/flower-fantasista/",out)
    def test_gta_specific(self):
        rows=hs.select_scenes("みこめっとのホロGTAの名場面は？")
        self.assertEqual(rows[0]["id"],"micomet-gtanews-2024")
        self.assertTrue(all(r["kind"]=="scene" for r in rows))
    def test_minecraft_description(self):
        out=hs.direct_scene_reply("みこめっとのマイクラの名場面は？")
        self.assertIn("ブーツ",out)
        self.assertIn("切り抜き説明",out)
        self.assertNotIn("元配信の6:10",out)
    def test_proposal_not_scene(self):
        self.assertIsNone(hs.direct_scene_reply("みこめっとのCarry The Glassの名場面は？"))
        out=hs.direct_scene_reply("みこめっとのCarry The Glassってどんな話？")
        self.assertIn("実際のプレイ配信は確認できない",out)
    def test_bakery(self):
        out=hs.direct_scene_reply("holoGTAのパン屋ファミリーの名場面は？")
        self.assertIn("ゲーム内",out)
        self.assertIn("現実の人間関係ではない",out)
    def test_okakoro(self):
        out=hs.direct_scene_reply("おかころの6th fes.の名場面を教えて")
        self.assertIn("if…",out)
        self.assertIn("2020年10月",out)
    def test_current_not_archive(self):
        self.assertIsNone(hs.direct_scene_reply("今日のみこめっとの配信予定は？"))
        self.assertIsNone(hs.direct_scene_reply("最近のおかころの名場面は？"))
    def test_explicit_search(self):
        self.assertIsNone(hs.direct_scene_reply("みこめっとのGTAについて調べて"))
    def test_unknown_year(self):
        self.assertEqual(hs.select_scenes("2026年のみこめっとのGTAの名場面"),[])
    def test_wrong_members(self):
        self.assertEqual(hs.select_scenes("みこちとぺこらの名場面"),[])
    def test_unknown_game(self):
        self.assertIsNone(hs.direct_scene_reply("みこめっとのポケモンの名場面は？"))
    def test_followup_from_same_history(self):
        out=hs.direct_scene_reply("その場面の出典は？",[{"role":"user","content":"みこめっとのGTAの名場面"}])
        self.assertIn("appbank.net",out)
    def test_general_chat(self):
        self.assertIsNone(hs.direct_scene_reply("Blenderのモデリングを教えて"))
    def test_article_candidates(self):
        good={"title":"みこちとすいちゃんのコラボ配信","body":"みこちとすいちゃんがゲームの企画に参加したと紹介する記事。具体的場面を確認するための候補記事です。","url":"https://example.com/public"}
        bad={"title":"みこちだけの配信","body":"みこちの配信についての公開記事。全く別の場面を紹介しているので候補にしてはいけません。","url":"https://example.com/wrong"}
        out=hs.rank_article_candidates("みこめっとのコラボ",[good,bad],["さくらみこ","星街すいせい"])
        self.assertIn("https://example.com/public",out)
        self.assertNotIn("wrong",out)
        self.assertEqual(hs.rank_article_candidates("今日のコラボ",[good],["さくらみこ"]), "")
    def test_bad_catalog(self):
        row=dict(hs.load_catalog()[0],source_type="official_metadata")
        with self.assertRaises(ValueError):
            hs.validate_catalog({"schema_version":1,"entries":[row]})
    def test_length_and_sources(self):
        for q in ["みこめっとの魅力","おかころの魅力","パン屋ファミリーの名場面","ぺこマリのコラボ"]:
            reply=hs.direct_scene_reply(q)
            self.assertLessEqual(len(reply),650)
            self.assertIn("https://",reply)

if __name__=="__main__":
    unittest.main()
