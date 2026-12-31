"""Public-source accumulation. No user conversations or generated summaries."""
from dataclasses import dataclass
from hashlib import sha256
import json
import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit, parse_qs

ARTICLE_HOSTS = frozenset(("hololive.hololivepro.com", "hololivepro.com",
    "www.hololivepro.com", "hololive-tsuushin.com", "www.hololive-tsuushin.com",
    "www.famitsu.com", "famitsu.com", "www.4gamer.net", "4gamer.net"))
FRESH = re.compile(r"今日|昨日|明日|最新|現在|今週|今月|直近|予定|配信中|検索して|調べて|確認して")
TOPICS = {
    "マイクラ": ("マイクラ", "Minecraft", "マインクラフト"),
    "コラボ": ("コラボ", "collab", "共演"),
    "歌": ("歌枠", "歌ってみた", "ライブ", "楽曲", "歌唱"),
    "大会": ("大会", "トーナメント", "優勝", "決勝"),
    "企画": ("企画", "チャレンジ", "対決"),
    "GTA": ("GTA", "グランド・セフト・オート"),
    "ARK": ("ARK",),
    "マリカ": ("マリカ", "マリオカート"),
    "ホロ鯖": ("ホロ鯖", "ホロサーバー"),
    "卒業": ("卒業",),
    "デビュー": ("デビュー", "初配信"),
    "炎上": ("炎上",),
    "事故": ("事故",),
    "休止": ("休止",),
    "初": ("初めて", "初共演", "初コラボ"),
}


def canonical_url(value):
    try:
        p = urlsplit(value or "")
        if p.scheme != "https" or p.username or p.password or p.port not in (None, 443):
            return ""
        host = p.hostname
        if host in ARTICLE_HOSTS and p.path.strip("/"):
            return urlunsplit(("https", host, p.path.rstrip("/"), "", ""))
        if host in ("x.com", "twitter.com", "www.x.com", "www.twitter.com"):
            m = re.fullmatch(r"/([A-Za-z0-9_]{1,15})/status/(\d+)/?", p.path)
            if m:
                return "https://x.com/" + m[1].lower() + "/status/" + m[2]
        if host in ("www.youtube.com", "youtube.com", "youtu.be"):
            v = p.path.strip("/") if host == "youtu.be" else (
                parse_qs(p.query).get("v", [""])[0] if p.path == "/watch" else "")
            if re.fullmatch(r"[A-Za-z0-9_-]{11}", v):
                return "https://www.youtube.com/watch?v=" + v
    except (TypeError, ValueError):
        pass
    return ""


def is_article(url):
    return bool(url and urlsplit(url).hostname in ARTICLE_HOSTS)


def tidy(value, limit):
    return " ".join(str(value or "").split())[:limit]


@dataclass(frozen=True)
class Record:
    source_hash: str
    url: str
    title: str
    body: str
    kind: str
    source_date: str
    members: tuple

    @property
    def rank(self):
        return {"metadata": 0, "snippet": 1, "article": 2, "official_post": 2}[self.kind]

    def values(self):
        return dict(source_hash=self.source_hash, url=self.url, title=self.title,
                    body=self.body, kind=self.kind, source_date=self.source_date,
                    members_json=json.dumps(self.members, ensure_ascii=False), quality=self.rank)


def record(url, title, body, kind, members, source_date=""):
    url = canonical_url(url)
    title, body = tidy(title, 500), tidy(body, 1800)
    members = tuple(sorted({tidy(m, 100) for m in members if m}))[:15]
    if not url or not title or not members or kind not in ("metadata", "snippet", "article", "official_post"):
        return None
    if kind == "article" and not is_article(url):
        return None
    if kind == "official_post" and not url.startswith("https://x.com/"):
        return None
    if kind in ("article", "official_post") and (len(body) < 35 or body == title):
        kind = "metadata"
    date = tidy(source_date, 40)
    return Record(sha256(url.encode()).hexdigest(), url, title, body, kind, date, members)


def fetch_public_article(url, get=None):
    """Fetch only a recognized public article URL; no credentials, redirects or large responses."""
    u = canonical_url(url)
    if not is_article(u):
        return "", ""
    try:
        import requests
        from bs4 import BeautifulSoup
        get = get or requests.get
        # canonical_url drops the final slash, but these sites redirect without it.
        target = u + "/" if urlsplit(url).path.endswith("/") else u
        with get(target, timeout=(3, 5), allow_redirects=False, stream=True,
                 headers={"User-Agent": "MochikoBot/1.0"}) as response:
            if response.status_code != 200 or "html" not in response.headers.get("Content-Type", "").lower():
                return "", ""
            chunks, size = [], 0
            for chunk in response.iter_content(16384):
                size += len(chunk)
                if size > 1024 * 1024:
                    return "", ""
                chunks.append(chunk)
        soup = BeautifulSoup(b"".join(chunks), "html.parser")
        article = soup.select_one("article") or soup.select_one("main")
        if not article:
            return "", ""
        time_node = article.select_one("time") or soup.select_one("time")
        # Read the date first: the header that holds it is removed below.
        date = (time_node.get("datetime") or time_node.get_text(strip=True)) if time_node else ""
        for node in article.select("script,style,nav,footer,header,aside"):
            node.decompose()
        body = tidy(" ".join(p.get_text(" ", strip=True) for p in article.select("p")), 1800)
        return body, tidy(date, 40)
    except Exception:
        return "", ""


def norm(value):
    return unicodedata.normalize("NFKC", str(value)).casefold()


def matching(query, members, records, limit=4):
    """Conservative reusable evidence: topic, all members, and requested year must match."""
    if not members or FRESH.search(query):
        return []
    q = norm(query)
    topics = [variants for variants in TOPICS.values() if any(norm(v) in q for v in variants)]
    years = set(re.findall(r"(?:19|20)\d{2}", q))
    if not topics and not years:
        return []
    ranked = []
    for r in records:
        if r.rank < 2 or not set(members).issubset(r.members):
            continue
        source = norm(r.title + " " + r.body)
        if not all(any(norm(v) in source for v in variants) for variants in topics):
            continue
        # Publication time alone cannot prove when an episode happened.
        if not all(year in source for year in years):
            continue
        ranked.append(r)
    return sorted(ranked, key=lambda r: (r.kind == "article", r.source_date), reverse=True)[:limit]


def render(records):
    return "\n".join(json.dumps({"種別": r.kind, "出典": r.url,
        "資料日付": r.source_date or "不明", "題名": r.title, "資料抜粋": r.body,
        "言及メンバー": r.members}, ensure_ascii=False) for r in records)
