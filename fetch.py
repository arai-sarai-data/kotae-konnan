"""「お答えすることは困難」率
衆議院・参議院の質問主意書に対する内閣の答弁書の全文を取得し、
「お答えすることは困難」「差し控える」など、答えないことを示す決まった言い回しを数える。
- 衆議院：公式サイトの回次別一覧（kaijiNNN_l.htm）→ 答弁本文（bNNNNNN.htm）
- 参議院：smartnews-smri/house-of-councillors の一覧（公式ページへのURL付き）→ 公式の答弁本文（tNNNNNN.htm）
答弁本文は一度取れば変わらないので raw/cache に保存して再利用する。
"""
import os
import re
import unicodedata
from collections import Counter, defaultdict

from lib import oc

oc.WAIT = float(os.environ.get("OC_WAIT", "1.0"))
FROM_KAIJI = int(os.environ.get("FROM_KAIJI", "148"))     # 第148回国会（2000年7月）以降：衆議院のHTML一覧がある範囲
SHU = "https://www.shugiin.go.jp/internet/itdb_shitsumon.nsf/html/shitsumon/"
SAN_CSV = "https://raw.githubusercontent.com/smartnews-smri/house-of-councillors/main/data/syuisyo.csv"
SAN_GIIN = "https://raw.githubusercontent.com/smartnews-smri/house-of-councillors/main/data/giin.csv"

# 答えないことを示す言い回し（表示名, 正規表現）。NFKC 正規化・空白除去後の本文に当てる。
EVADE = [
    ("お答えすることは困難", r"(お|御)?答えする?ことは(困難|できない|できません)"),
    ("答弁を差し控える", r"(お答え|答弁|回答|お示し|申し上げること)(すること)?(は|を)差し控え"),
    ("お答えする立場にない", r"(お答え|答弁|コメント)(する|を申し上げる)立場にない"),
    ("一概にお答えすることは困難", r"一概に(は)?(お答え|申し上げ|言え|述べ)"),
    ("仮定の質問", r"仮定の(御)?質問"),
]
UNKNOWN = [
    ("承知していない", r"承知して(い)?(ない|おらず|いません)"),
    ("把握していない", r"把握して(い)?(ない|おらず|いません)"),
]
MAIN = [p for _, p in EVADE[:3]]      # 「答えない」率の判定に使う中心の言い回し
THEMES = [
    ("政治とカネ", r"政治資金|裏金|パーティー券|政治献金|企業献金|政党交付金|収支報告"),
    ("森友・加計・桜", r"森友|加計|桜を見る会|学校法人"),
    ("公文書・情報公開", r"公文書|行政文書|情報公開|黒塗り|廃棄"),
    ("宗教団体", r"統一教会|世界平和統一家庭連合|宗教法人"),
    ("防衛・安全保障", r"防衛|自衛隊|安全保障|武器|ミサイル|敵基地"),
    ("外交", r"外交|条約|大使館|北朝鮮|中国|韓国|ロシア|米国|アメリカ"),
    ("沖縄・米軍基地", r"沖縄|辺野古|普天間|米軍|地位協定"),
    ("皇室", r"皇室|皇位|天皇|皇族"),
    ("原発・エネルギー", r"原子力|原発|エネルギー|電力"),
    ("警察・検察・司法", r"警察|検察|捜査|裁判|刑事|公安"),
    ("新型コロナ", r"新型コロナ|コロナウイルス|ワクチン"),
    ("税・財政", r"税|財政|予算|国債|消費税"),
    ("年金・医療・介護", r"年金|医療|介護|社会保障|保険"),
    ("教育・子ども", r"教育|学校|子ども|子供|保育|大学"),
    ("外国人・入管", r"外国人|入管|難民|在留|移民"),
    ("災害", r"震災|災害|豪雨|津波|地震"),
    ("憲法", r"憲法"),
]
ERA = {"明治": 1867, "大正": 1911, "昭和": 1925, "平成": 1988, "令和": 2018}


def norm(s):
    s = unicodedata.normalize("NFKC", s)
    return re.sub(r"\s+", "", s)


def text_of(html):
    html = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", html)
    t = re.sub(r"(?s)<[^>]+>", "\n", html)
    t = re.sub(r"&nbsp;", " ", t)
    t = re.sub(r"&amp;", "&", t)
    return t


KANJI = {"〇": 0, "零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def kanum(t):
    """'二十一' '三十' '十' '8' → 数。"""
    if t == "元":
        return 1
    if t.isdigit():
        return int(t)
    if "十" in t:
        a, _, b = t.partition("十")
        return (KANJI.get(a, 1) if a else 1) * 10 + (KANJI.get(b, 0) if b else 0)
    n = 0
    for ch in t:
        n = n * 10 + KANJI.get(ch, 0)
    return n


def wareki(s):
    m = re.search(r"(明治|大正|昭和|平成|令和)([元\d〇一二三四五六七八九十]+)年([\d〇一二三四五六七八九十]+)月([\d〇一二三四五六七八九十]+)日", s)
    if not m:
        return ""
    y = ERA[m.group(1)] + kanum(m.group(2))
    return "%04d-%02d-%02d" % (y, kanum(m.group(3)), kanum(m.group(4)))


def parse_answer(html):
    """答弁書の本文から 署名した総理・答弁日・本文 を取り出す。"""
    t = unicodedata.normalize("NFKC", text_of(html))
    n = re.sub(r"\s+", "", t)
    i = n.find("答弁本文")
    if i < 0:
        i = n.find("答弁書")
    body = n[i:] if i >= 0 else n
    pm = ""
    m = re.search(r"内閣総理大臣(臨時代理)?(.{2,14}?)(衆議院議長|参議院議長)", body[:600])
    if m and not m.group(1):
        pm = re.sub(r"国務大臣.*$", "", m.group(2))
    date = wareki(body[:600]) or wareki(body)
    return pm, date, body


def count(body, pats):
    return sum(len(re.findall(p, body)) for p in pats)


# ---------------- 衆議院 ----------------
def shugiin_list():
    """回次ごとの一覧ページ kaijiNNN_l.htm を、第147回から順に、ページがなくなるまで読む。"""
    kaiji, miss, k = [], 0, FROM_KAIJI
    pages = {}
    while miss < 3 and k < 400:
        try:
            pages[k] = oc.decode(oc.get(SHU + "kaiji%03d_l.htm" % k, retries=2))
            kaiji.append(k)
            miss = 0
        except oc.DataError:
            miss += 1
        k += 1
    oc.check(len(kaiji) > 50, "衆議院の回次一覧が読めません(%d)" % len(kaiji))
    out = []
    for k in kaiji:
        url = SHU + "kaiji%03d_l.htm" % k
        html = pages[k]
        n0 = len(out)
        for tr in re.findall(r"(?is)<tr\b.*?</tr>", html):
            ans = oc.links(url, r"/b\d{6}\.htm$", html=tr)
            if not ans:
                continue
            cells = [re.sub(r"\s+", " ", re.sub(r"(?s)<[^>]+>", " ", c)).strip() for c in re.findall(r"(?is)<td\b[^>]*>(.*?)</td>", tr)]
            if len(cells) < 3:
                continue
            q = oc.links(url, r"/a\d{6}\.htm$", html=tr)
            out.append({"house": "衆", "kaiji": k, "no": cells[0], "title": cells[1],
                        "who": re.sub(r"君$", "", cells[2]).replace("　", " ").strip(),
                        "ans_url": ans[0], "q_url": q[0] if q else ""})
        oc.log("衆 第%d回" % k, len(out) - n0)
    return out


# ---------------- 参議院 ----------------
def sangiin_list():
    df = oc.read_csv(oc.get(SAN_CSV))
    c_k, c_t, c_w = oc.col(df, "提出回次"), oc.col(df, "件名"), oc.col(df, "提出者")
    c_a, c_q = oc.col(df, "答弁本文", "html"), oc.col(df, "質問本文", "html")
    c_n, c_r = oc.col(df, "提出番号"), oc.col(df, "答弁書受領日")
    oc.check(len(df) > 5000, "参議院の質問主意書一覧が少なすぎます(%d)" % len(df))
    out = []
    for r in df.to_dict("records"):
        k = int(oc.num(r[c_k]) or 0)
        if k < FROM_KAIJI or not r[c_a].startswith("http") or not r[c_r]:
            continue
        out.append({"house": "参", "kaiji": k, "no": r[c_n], "title": r[c_t], "who": r[c_w].replace("　", " ").strip(),
                    "ans_url": r[c_a], "q_url": r[c_q], "recv": r[c_r]})
    return out


def sangiin_groups():
    try:
        df = oc.read_csv(oc.get(SAN_GIIN))
        c_n, c_g = oc.col(df, "議員氏名"), oc.col(df, "会派")
        return {re.sub(r"\s", "", r[c_n]): r[c_g] for r in df.to_dict("records")}
    except Exception as e:   # noqa  会派はおまけ情報なので、取れなくても続ける
        oc.log("参議院の会派を取得できませんでした", e)
        return {}


STORE = oc.OUT / "answers-v2.json.gz"     # 読み取り済みの答弁書（次回はこれを使い、新しいものだけ取りに行く）


def load_store():
    import gzip, json
    if STORE.exists():
        try:
            with gzip.open(STORE, "rt", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:  # noqa
            oc.log("保存済みの答弁書を読めません", e)
    return {}


def save_store(st):
    import gzip, json
    with gzip.open(STORE, "wt", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, separators=(",", ":"))


def run():
    items = shugiin_list() + sangiin_list()
    store = load_store()
    oc.check(len(items) > 8000, "質問主意書が少なすぎます(%d)" % len(items))
    oc.log("答弁書", len(items), "通（未取得のものを取りに行きます）")
    rows = []
    fail = 0
    for i, it in enumerate(items):
        st = store.get(it["ans_url"])
        if st is None:
            name = re.sub(r"^https?://", "", it["ans_url"]).replace("/", "_")
            try:
                html = oc.decode(oc.get(it["ans_url"], cache="ans/" + name, retries=2))
            except oc.DataError as e:
                fail += 1
                oc.log("skip", e)
                continue
            pm, date, body = parse_answer(html)
            if len(body) < 50 or "答弁" not in body[:200]:
                fail += 1
                continue
            hits = {lab: len(re.findall(p, body)) for lab, p in EVADE + UNKNOWN}
            st = {"pm": pm, "date": date, "hits": hits, "main": count(body, MAIN),
                  "evade": sum(hits[l] for l, _ in EVADE if not l.startswith("一概"))}  # 「一概に…困難」は「困難」に含まれるので二重に数えない
            store[it["ans_url"]] = st
            if len(store) % 1000 == 0:
                save_store(store)
        rows.append(dict(it, pm=st["pm"], date=st["date"] or it.get("recv", ""), hits=st["hits"], main=st["main"], evade=st["evade"]))
        if i % 500 == 0:
            oc.log("答弁書", i, "/", len(items))
    save_store(store)
    oc.check(fail < len(items) * 0.05, "答弁書の取得・読み取りの失敗が多すぎます(%d/%d)" % (fail, len(items)))
    no_pm = sum(1 for r in rows if not r["pm"])
    oc.log("総理の署名を読めない答弁書", no_pm, "例:", [r["ans_url"] for r in rows if not r["pm"]][:3])
    oc.check(no_pm < len(rows) * 0.10, "答弁書から総理大臣の署名を読めないものが多すぎます(%d/%d)" % (no_pm, len(rows)))
    no_date = sum(1 for r in rows if not r["date"])
    oc.check(no_date < len(rows) * 0.05, "答弁日を読めないものが多すぎます(%d)" % no_date)
    rate_all = sum(1 for r in rows if r["main"]) / len(rows)
    oc.check(0.02 < rate_all < 0.95, "「答えない」率が想定外です(%.3f)。言い回しの判定を確認してください" % rate_all)
    groups = sangiin_groups()

    # 内閣（署名した総理）別。同じ総理が複数回でも、期間の切れ目で分ける
    rows.sort(key=lambda r: r["date"])
    for i in range(1, len(rows)):
        if not rows[i]["pm"]:
            rows[i]["pm"] = rows[i - 1]["pm"]
    rows = [r for r in rows if r["pm"]]
    cab, last = [], None
    for r in rows:
        if r["pm"] != last:
            cab.append({"pm": r["pm"], "start": r["date"], "rows": []})
            last = r["pm"]
        cab[-1]["rows"].append(r)
    # ごく短い入れ替わり（日付の誤りなど）は前の内閣にまとめる
    merged = []
    for c in cab:
        if merged and len(c["rows"]) < 5 and merged[-1]["pm"] != c["pm"]:
            merged[-1]["rows"] += c["rows"]
            continue
        if merged and merged[-1]["pm"] == c["pm"]:
            merged[-1]["rows"] += c["rows"]
            continue
        merged.append(c)

    def stat(rs):
        n = len(rs)
        return {"n": n, "rate": sum(1 for r in rs if r["main"]) / n if n else None,
                "per": sum(r["evade"] for r in rs) / n if n else None,
                "unk": sum(1 for r in rs if r["hits"]["承知していない"] + r["hits"]["把握していない"]) / n if n else None}

    cab_rows = []
    seen = Counter()
    for c in merged:
        if len(c["rows"]) < 20:
            continue
        seen[c["pm"]] += 1
        end = c["rows"][-1]["date"]
        label = "%s内閣" % c["pm"]
        if seen[c["pm"]] > 1 or sum(1 for x in merged if x["pm"] == c["pm"] and len(x["rows"]) >= 20) > 1:
            label += "（%s〜）" % c["start"][:4]
        cab_rows.append(dict(stat(c["rows"]), cabinet=label, pm=c["pm"], period="%s〜%s" % (c["start"][:7], end[:7])))
    oc.check(len(cab_rows) >= 8, "内閣の区切りが少なすぎます(%d)" % len(cab_rows))
    chrono = list(cab_rows)

    year = defaultdict(list)
    for r in rows:
        if r["date"]:
            year[r["date"][:4]].append(r)
    year_rows = [dict(stat(v), year=y) for y, v in sorted(year.items()) if len(v) >= 30]

    who = defaultdict(list)
    for r in rows:
        for w in re.split(r"[、,]", r["who"]):
            w = re.sub(r"君?外[一二三四五六七八九十\d]+名$|君$", "", re.sub(r"\s", "", w))   # 「田村智子君外三名」→ 提出者本人
            if w:
                who[w].append(r)
    who_rows = []
    for w, rs in who.items():
        if len(rs) < 15:
            continue
        hs = sorted({r["house"] for r in rs})
        g = groups.get(w, "")
        who_rows.append(dict(stat(rs), who=w, house="・".join(h + "議院" for h in hs), group=g, last=max(r["date"] for r in rs)[:4]))
    oc.check(len(who_rows) > 50, "質問者の集計が少なすぎます(%d)" % len(who_rows))

    th_rows = []
    for lab, pat in THEMES:
        rs = [r for r in rows if re.search(pat, r["title"])]
        if len(rs) >= 30:
            th_rows.append(dict(stat(rs), theme=lab))
    phrase_rows = []
    for lab, _ in EVADE + UNKNOWN:
        tot = sum(r["hits"][lab] for r in rows)
        phrase_rows.append({"phrase": lab, "total": tot, "docs": sum(1 for r in rows if r["hits"][lab]) / len(rows)})

    recent = [r for r in rows if r["main"]]
    recent.sort(key=lambda r: (r["date"], r["evade"]), reverse=True)
    recent_rows = [{"title": r["title"], "title_url": r["ans_url"], "who": r["who"], "house": r["house"] + "議院",
                    "date": r["date"], "evade": r["evade"]} for r in recent[:500]]
    many = sorted(rows, key=lambda r: -r["evade"])[:300]
    many_rows = [{"title": r["title"], "title_url": r["ans_url"], "who": r["who"], "house": r["house"] + "議院",
                  "date": r["date"], "evade": r["evade"], "cabinet": "%s内閣" % r["pm"]} for r in many]

    period = "%s〜%s" % (rows[0]["date"], rows[-1]["date"])
    meth = ("衆議院・参議院の質問主意書（第%d回国会以降、%s、%d通）への答弁書の全文を集め、"
            "「お答えすることは困難」「答弁を差し控える」「お答えする立場にない」のいずれかを1回以上含む答弁書を『答えない答弁書』として数えました。"
            "1通あたりの回数には「仮定の質問」も含めています（「一概にお答えすることは困難」は「お答えすることは困難」の一部として数えます）。"
            "内閣は答弁書に署名した内閣総理大臣で分けています（同じ人が2度首相になった場合は別に数えます）。" % (FROM_KAIJI, period, len(rows)))
    meth_en = ("Full texts of %d cabinet answers to written questions in both houses (from the %dth Diet session, %s). "
               "An answer counts as 'not answering' if it contains 'difficult to answer', 'refrain from answering' or 'not in a position to answer' at least once. "
               "Cabinets are identified by the prime minister who signed the answer." % (len(rows), FROM_KAIJI, period))
    cnum = lambda k, l, le, f="pct", bar=False: {"key": k, "label": l, "label_en": le, "type": "num", "fmt": f, "bar": bar}
    cols_stat = [cnum("rate", "「答えない」率", "Not-answering rate", bar=True), cnum("per", "1通あたりの回数", "Phrases per answer", "2"),
                 cnum("unk", "「承知していない」等の率", "'Not aware' rate"), cnum("n", "答弁書の数", "Answers", None)]
    R = []
    R.append({"id": "cabinet", "tab": "内閣別", "tab_en": "By cabinet", "title": "内閣別「お答えすることは困難」率",
              "title_en": "'We cannot answer' rate by cabinet", "desc": "答弁書のうち、答えない言い回しを含むものの割合が高い順。",
              "rows": sorted(cab_rows, key=lambda x: -x["rate"]), "method": meth, "method_en": meth_en,
              "share_label": "cabinet", "share_value": "rate",
              "columns": [{"key": "cabinet", "label": "内閣", "label_en": "Cabinet"}, {"key": "period", "label": "期間", "label_en": "Period"}] + cols_stat})
    R.append({"id": "year", "tab": "年ごとの推移", "tab_en": "By year", "title": "「お答えすることは困難」率の推移（年別）",
              "title_en": "'We cannot answer' rate by year", "rows": year_rows, "method": meth, "method_en": meth_en,
              "share_label": "year", "share_value": "rate", "chart": {"type": "line", "x": "year", "y": "rate"},
              "columns": [{"key": "year", "label": "年", "label_en": "Year"}] + cols_stat})
    R.append({"id": "theme", "tab": "テーマ別", "tab_en": "By topic", "title": "質問のテーマ別「答えない」率",
              "title_en": "'We cannot answer' rate by question topic", "desc": "質問の件名に含まれる言葉でテーマを分けました（1つの質問が複数のテーマに入ることがあります）。",
              "rows": sorted(th_rows, key=lambda x: -x["rate"]), "method": meth, "method_en": meth_en, "share_label": "theme", "share_value": "rate",
              "columns": [{"key": "theme", "label": "テーマ", "label_en": "Topic"}] + cols_stat})
    wr = sorted(who_rows, key=lambda x: -x["rate"])
    R.append({"id": "who", "tab": "質問者別", "tab_en": "By questioner", "title": "「答えない」と返されることが多い質問者",
              "title_en": "Questioners most often told 'we cannot answer'", "desc": "答弁書を15通以上受け取った議員。答えにくい質問をしているほど高くなります（議員の評価ではありません）。",
              "rows": wr, "method": meth, "method_en": meth_en, "share_label": "who", "share_value": "rate",
              "trend": oc.trend(wr, "house", 30, "人", "人"),
              "columns": [{"key": "who", "label": "質問者", "label_en": "Questioner"}, {"key": "house", "label": "院", "label_en": "House"},
                          {"key": "group", "label": "会派（参議院）", "label_en": "Group (upper house)"}, {"key": "last", "label": "最後の質問", "label_en": "Last year"}] + cols_stat})
    R.append({"id": "recent", "tab": "最近の答えない答弁", "tab_en": "Recent", "title": "最近の「お答えすることは困難」答弁書",
              "title_en": "Recent answers that declined to answer", "rows": recent_rows, "method": meth, "method_en": meth_en,
              "share_label": "title", "share_value": "evade", "chart": False,
              "columns": [{"key": "title", "label": "件名（答弁書へ）", "label_en": "Question (link to answer)", "type": "link"},
                          {"key": "who", "label": "質問者", "label_en": "Questioner"}, {"key": "house", "label": "院", "label_en": "House"},
                          {"key": "date", "label": "答弁日", "label_en": "Date"}, cnum("evade", "答えない言い回しの数", "Phrases", None, True)]})
    R.append({"id": "most", "tab": "最も答えなかった答弁書", "tab_en": "Most evasive", "title": "答えない言い回しが最も多い答弁書",
              "title_en": "Answers with the most refusals", "rows": many_rows, "method": meth, "method_en": meth_en,
              "share_label": "title", "share_value": "evade", "chart": False,
              "columns": [{"key": "title", "label": "件名（答弁書へ）", "label_en": "Question (link to answer)", "type": "link"},
                          cnum("evade", "答えない言い回しの数", "Phrases", None, True), {"key": "cabinet", "label": "内閣", "label_en": "Cabinet"},
                          {"key": "who", "label": "質問者", "label_en": "Questioner"}, {"key": "date", "label": "答弁日", "label_en": "Date"}]})
    R.append({"id": "phrase", "tab": "言い回し", "tab_en": "Phrases", "title": "答えないときの決まり文句",
              "title_en": "Stock phrases for not answering", "rows": sorted(phrase_rows, key=lambda x: -x["total"]), "method": meth, "method_en": meth_en,
              "share_label": "phrase", "share_value": "total",
              "columns": [{"key": "phrase", "label": "言い回し", "label_en": "Phrase"}, cnum("total", "使われた回数", "Times used", None, True),
                          cnum("docs", "含む答弁書の割合", "Share of answers")]})
    R.insert(0, R.pop(1))      # 最初のタブは年ごとの推移（どの政権かより、長期の傾向が主役）
    y0, y1 = year_rows[0], year_rows[-1]
    meta = {"data_period": period,
            "headline": "答弁書で「お答えすることは困難」などと答えない割合は、%s年の%.0f%%から%s年は%.0f%%に。%s" % (
                y0["year"], y0["rate"] * 100, y1["year"], y1["rate"] * 100,
                "政権が代わっても上がる傾向が続いています。" if y1["rate"] > y0["rate"] * 1.5 else ""),
            "headline_en": "The share of cabinet answers that decline to answer rose from %.0f%% in %s to %.0f%% in %s, across changes of government." % (
                y0["rate"] * 100, y0["year"], y1["rate"] * 100, y1["year"]),
            "stats": [{"label": "調べた答弁書", "label_en": "Answers analysed", "value": len(rows), "unit": "通"},
                      {"label": "全体の「答えない」率", "label_en": "Overall rate", "value": rate_all, "fmt": "pct"},
                      {"label": "「お答えすることは困難」等の使用回数", "label_en": "Refusal phrases used",
                       "value": sum(r["evade"] for r in rows), "unit": "回"}],
            "sources": [{"name": "質問主意書・答弁書", "org": "衆議院", "url": SHU + "menu_m.htm".replace("menu_m.htm", "kaiji%03d_l.htm" % FROM_KAIJI), "license": "公式サイトの公開情報（出典明記）"},
                        {"name": "質問主意書・答弁書", "org": "参議院", "url": "https://www.sangiin.go.jp/japanese/joho1/kousei/syuisyo/syuisyo.htm", "license": "公式サイトの公開情報（出典明記）"},
                        {"name": "参議院 質問主意書・議員の一覧（整理済みデータ）", "org": "smartnews-smri/house-of-councillors", "url": "https://github.com/smartnews-smri/house-of-councillors", "license": "MIT"}]}
    search = [{"n": x["who"], "s": x["house"] + (" " + x["group"] if x["group"] else ""), "k": [["「答えない」率", "%.1f%%" % (x["rate"] * 100)], ["答弁書", "%d通" % x["n"]]]} for x in who_rows]
    search += [{"n": x["cabinet"], "s": x["period"], "k": [["「答えない」率", "%.1f%%" % (x["rate"] * 100)], ["答弁書", "%d通" % x["n"]]]} for x in cab_rows]
    search += [{"n": x["title"], "s": "%s %s %s" % (x["who"], x["house"], x["date"]), "k": [["答えない言い回し", "%d回" % x["evade"]]], "u": x["title_url"]} for x in recent_rows[:300]]
    oc.write(meta, R, search=search)


if __name__ == "__main__":
    oc.main(run)
