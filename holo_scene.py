"""Reviewed, source-backed Hololive scenes. Pure retrieval; no network or secrets."""
from functools import lru_cache
from pathlib import Path
import json
import re
import unicodedata
from urllib.parse import urlparse

CATALOG = Path(__file__).with_name("holo_scene_catalog.json")
ALIASES = {
    "さくらみこ": ("さくらみこ","みこち","みこちゃん","miko"),
    "星街すいせい": ("星街すいせい","すいちゃん","すいせい","suisei"),
    "猫又おかゆ": ("猫又おかゆ","おかゆん","おかゆ","okayu"),
    "戌神ころね": ("戌神ころね","ころさん","ころね","korone"),
    "白上フブキ": ("白上フブキ","フブちゃん","フブキ","fubuki"),
    "百鬼あやめ": ("百鬼あやめ","お嬢","あやめ","ayame"),
    "大神ミオ": ("大神ミオ","ミオしゃ","ミオ","mio"),
    "天音かなた": ("天音かなた","かなたそ","かなた","kanata"),
    "兎田ぺこら": ("兎田ぺこら","ぺこーら","ぺこら","pekora"),
    "宝鐘マリン": ("宝鐘マリン","船長","マリン","marine"),
}
UNITS = {
    "みこめっと":(("みこめっと","micomet"),("さくらみこ","星街すいせい")),
    "おかころ":(("おかころ","okakoro"),("猫又おかゆ","戌神ころね")),
    "あやふぶみ":(("あやふぶみ","ayafubumi"),("白上フブキ","百鬼あやめ","大神ミオ")),
    "パン屋ファミリー":(("パン屋ファミリー","パン屋一家"),("戌神ころね","大神ミオ","天音かなた")),
    "ぺこマリ":(("ぺこまり","pekomari"),("兎田ぺこら","宝鐘マリン")),
}
SOURCE_LABEL = {
    "official_report":"公式レポート",
    "article_report":"取材・紹介記事",
    "fan_article":"ファン記事",
    "clip_description":"切り抜き説明",
    "official_metadata":"公式配信概要",
    "official_announcement":"公式告知",
}
SOURCE_WEIGHT = {"official_report":4,"article_report":3,"fan_article":1,"clip_description":1,
                 "official_metadata":2,"official_announcement":2}
SCENE_WORDS = ("魅力","名場面","エピソード","好き","面白","印象","コラボ","どんな","何があった",
               "何した","具体的","ビジネス","元ネタ","懐かし","てぇてぇ","神回","思い出","教えて")
FRESH_WORDS = ("今配信","配信中","今日","昨日","明日","最新","最近","今夜","何時","予定","次の配信","今週","現在")
EXPLICIT_SEARCH = ("調べて","検索して","調査して","最新情報","確認して")
GENERAL_TAGS = {"ゲーム","ライブ","デュエット","楽曲","フェス","歌","コラボ","配信","ダンス","企画","衣装","ニュース"}
# Everyday words: they point to a card only when its members are also named.
WEAK_TAGS = {"警察","if","MV","ガラス","プレゼント","ブーツ","ギフト","主催","メドレー","ラップ","仲直り",
             "最終回","追いかけっこ","マイクラ","Minecraft","パン屋","6th","ソロライブ","初ソロライブ","並走","即興劇",
             "ロールプレイ","協力ゲーム","ゲーム対決","ビジネスメール"}
# One member alone needs an explicit request for a past scene, not just "好き" or "教えて".
SINGLE_WORDS = ("名場面","エピソード","神回","てぇてぇ","思い出","懐かし")
FOLLOWUP_WORDS = ("それ","その話","その場面","ソース","出典","いつ","詳しく","元動画","どの配信")

def norm(s):
    return unicodedata.normalize("NFKC",str(s or "")).casefold()

def is_https(url):
    try:
        p=urlparse(url)
        return p.scheme=="https" and bool(p.hostname) and not p.username and not p.password
    except (TypeError,ValueError):
        return False

def validate_catalog(data):
    if data.get("schema_version") != 1 or not isinstance(data.get("entries"),list):
        raise ValueError("invalid catalog schema")
    seen=set()
    for row in data["entries"]:
        required=("id","members","unit","kind","source_type","source_url","locator","title","tags","fact","fan_angle")
        if any(k not in row or not row[k] for k in required):
            raise ValueError("incomplete scene card")
        if row["id"] in seen:
            raise ValueError("duplicate scene id")
        seen.add(row["id"])
        if row["source_type"] not in SOURCE_LABEL or row["kind"] not in ("scene","event","proposal"):
            raise ValueError("invalid evidence kind")
        if row["kind"]=="scene" and row["source_type"] in ("official_metadata","official_announcement"):
            raise ValueError("metadata alone is not scene proof")
        if not is_https(row["source_url"]) or row.get("original_url") and not is_https(row["original_url"]):
            raise ValueError("invalid source URL")
        if not isinstance(row["members"],list) or not isinstance(row["tags"],list):
            raise ValueError("invalid members/tags")
        if len(row["fact"])>450 or len(row["fan_angle"])>200:
            raise ValueError("scene card too long")
    return tuple(data["entries"])

@lru_cache(maxsize=1)
def load_catalog():
    return validate_catalog(json.loads(CATALOG.read_text(encoding="utf-8")))

def identify(query):
    q=norm(query)
    members=set()
    unit=None
    for label,(aliases,names) in UNITS.items():
        if any(norm(a) in q for a in (label,*aliases)):
            members.update(names)
            unit=label
    for name,aliases in ALIASES.items():
        if any(norm(a) in q for a in aliases):
            members.add(name)
    return members,unit

def tag_hits(query,row):
    q=norm(query)
    general={norm(g) for g in GENERAL_TAGS}
    def present(tag):
        if re.fullmatch(r"[a-z0-9 ]+",tag):
            return re.search(r"(?<![a-z0-9])"+re.escape(tag)+r"(?![a-z0-9])",q)
        return tag in q
    return {norm(t) for t in row["tags"] if norm(t) not in general and present(norm(t))}

def contextual_query(query,history):
    q=norm(query)
    members,unit=identify(q)
    if members or not any(w in q for w in FOLLOWUP_WORDS):
        return query
    # Only the current user's immediately preceding messages; never another user's records.
    for h in reversed((history or [])[-6:]):
        if h.get("role")=="user" and h.get("content") != query and identify(h.get("content",""))[0]:
            return h["content"]+" "+query
    return query

def select_scenes(query, history=None, catalog=None, limit=3):
    if any(norm(w) in norm(query) for w in FRESH_WORDS):
        return []
    rows=list(load_catalog() if catalog is None else catalog)
    q=contextual_query(query,history)
    qn=norm(q)
    members,unit=identify(q)
    all_hits=set().union(*(tag_hits(q,r) for r in rows)) if rows else set()
    if not members and not all_hits-{norm(t) for t in WEAK_TAGS}:
        return []
    if len(members)==1 and not all_hits and q==query and not any(norm(w) in qn for w in SINGLE_WORDS):
        return []
    if not all_hits and not any(norm(w) in qn for w in SCENE_WORDS+FOLLOWUP_WORDS):
        return []
    # Do not substitute unrelated archives for a named game not represented in the catalog.
    if any(w in qn for w in ("ポケモン","テトリス","valorant","エーペックス","apex","スプラトゥーン")) and not all_hits:
        return []
    years=set(re.findall(r"(?<!\d)20[0-9]{2}(?!\d)",qn))
    want_scene=any(w in qn for w in ("名場面","神回","何があった","何した","面白い場面"))
    scored=[]
    for r in rows:
        rm=set(r["members"])
        if members and not members.issubset(rm):
            continue
        if unit and r["unit"]!=unit:
            continue
        hits=tag_hits(q,r)
        if all_hits and not hits:
            continue
        if years and not any(str(r.get("event_date") or "").startswith(y) for y in years):
            continue
        if want_scene and r["kind"]!="scene":
            continue
        score=len(hits)*10+len(members&rm)*4+SOURCE_WEIGHT[r["source_type"]]
        score+=5 if r["kind"]=="scene" else 0
        if unit==r["unit"]:
            score+=3
        scored.append((score,r))
    return [r for _,r in sorted(scored,key=lambda x:(-x[0],x[1]["id"]))[:limit]]

def describe_date(row):
    if row.get("event_date"):
        return row["event_date"]
    if row.get("source_date"):
        return row["source_date"]+"の記事"
    return "日付未確認"

def source_line(row):
    return f"{SOURCE_LABEL[row['source_type']]}: {row['source_url']}"

def render_context(rows):
    return "\n\n".join(f"[{r['id']}] {r['title']} ({describe_date(r)})\n"
        f"確認範囲:{r['kind']} / {r['locator']}\n事実:{r['fact']}\n"
        f"感想候補:{r['fan_angle']}\n{source_line(r)}" for r in rows)

def direct_scene_reply(query,history=None):
    """Use evidence-only fallback for an archival question, never current status."""
    if any(norm(w) in norm(query) for w in EXPLICIT_SEARCH):
        return None
    rows=select_scenes(query,history)
    if not rows:
        return None
    a=rows[0]
    # Two concrete contrasting examples for broad unit appeal, if available.
    q=norm(query)
    if any(w in q for w in ("魅力","どこが好き","どう思う")) and len(rows)>1:
        b=rows[1]
        out=(f"あてぃしは具体的には、{describe_date(a)}の{a['title']}が好きなポイント！"
             f"{a['fact']}\n{a['fan_angle']}\n{source_line(a)}")
        if len(out)+len(b["title"])+len(b["source_url"])<455:
            out+=f"\nもう一つは{b['title']}（{describe_date(b)}）！ {source_line(b)}"
        return out
    prefix=("配信概要では" if a["source_type"]=="official_metadata" else
            "記事で確認できるのは" if a["kind"]=="proposal" else
            "具体的に挙げるなら")
    return f"{prefix}、{describe_date(a)}の「{a['title']}」だね！{a['fact']}\n{a['fan_angle']}\n{source_line(a)}"

def is_archive_request(query):
    q=norm(query)
    return not any(norm(w) in q for w in FRESH_WORDS) and any(norm(w) in q for w in SCENE_WORDS)


def rank_article_candidates(query,articles,members,limit=4):
    """Search existing public article text; candidates are not curated facts."""
    if not is_archive_request(query) or not members:
        return ""
    q=norm(query)
    scored=[]
    seen=set()
    for item in articles:
        url=item.get("url","")
        if not is_https(url) or url in seen:
            continue
        title=str(item.get("title") or "")
        body=str(item.get("body") or "")
        if not title or len(body)<40:
            continue
        hay=norm(title+" "+body)
        years=re.findall(r"(?<!\d)20[0-9]{2}(?!\d)",q)
        if years and not any(y in hay for y in years):
            continue
        mentioned=set()
        for name in members:
            if any(norm(alias) in hay for alias in ALIASES.get(name,(name,))):
                mentioned.add(name)
        if not set(members).issubset(mentioned):
            continue
        # Prefer explicit shared event descriptions, not a list of member names.
        if not any(w in hay for w in ("コラボ","共演","配信","ライブ","企画","場面","対決","ゲスト")):
            continue
        qgrams={q[i:i+2] for i in range(len(q)-1)}
        score=sum(g in hay for g in qgrams)+sum(g in norm(title) for g in qgrams)
        seen.add(url)
        scored.append((score,title,body,url,str(item.get("collected") or "")))
    lines=[]
    for _,title,body,url,collected in sorted(scored,reverse=True)[:limit]:
        lines.append(f"候補:{title}\n資料要約用抜粋（本文から確認できる範囲のみ）:{body[:500]}\n取得日:{collected or '不明'} / 出典:{url}")
    return "\n\n".join(lines)


SCENE_PROMPT = """【確認済み場面カードの使い方】
- ホロリスの具体的な会話では、関連するカードから出来事・日付・出典を一つ以上優先。
- 公式レポート、取材記事、ファン記事、切り抜き説明、配信概要を区別する。
- source_type が official_metadata / official_announcement のカードは実際の場面や結果の証拠ではない。
- 作品名・公開日時・配信説明から場面を推測しない。切り抜きの時刻は元配信の時刻に変換しない。
- ゲーム内のロールプレイを現実の人物関係と混同しない。
- 感想候補は意見として扱い、実際に見た体験を偽装しない。
- 未レビューの記事候補はタイトルと本文で根拠を確認し、曖昧なら断定しない。未収録の質問は既存Web補完へ。最新情報は既存配信/ニュース経路へ。
"""

if __name__=="__main__":
    rows=load_catalog()
    print(f"{len(rows)} reviewed scene cards.")
