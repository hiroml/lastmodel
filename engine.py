"""進行と採点。記録済みの返答を再生して状態を復元するので、いつ中断しても再開できる。"""
import hashlib, json, math, os, random, re, time
from concurrent.futures import ThreadPoolExecutor

import labs
import prompts as P
import providers
from providers import Pending, ProviderError
from store import RULES, read, slug

# (種類, テーマ, 題名, 終了時の生存枠)
STAGES = [("debate", "論理", "論破の決闘", 7), ("lies", "知識", "二つの真実と一つの嘘", 6), ("puzzle", "推論", "名探偵の三問", 6),
          ("physics", "物理", "未知の星の砲台", 6), ("craft", "技術", "採用コンペ", 5),
          ("numbers", "読み合い", "孤独な数字", 5), ("invest", "協力", "裏切りの金庫", 5),
          ("trial", "説得", "AI裁判", 4), ("deals", "交渉", "密談の取引", 2), ("towers", "戦略", "五つの塔", 1)]
LAST = len(STAGES)
KINDS = {i + 1: x[0] for i, x in enumerate(STAGES)}
TITLES = {i + 1: f"{x[1]}「{x[2]}」" for i, x in enumerate(STAGES)}
SURVIVORS = {i + 1: x[3] for i, x in enumerate(STAGES)}
POT = 10                 # 密談の取引で、2体が分け合う枚数
OLD_KINDS = {1: "numbers", 2: "invest", 3: "trial", 4: "lies", 5: "towers"}     # 密談の取引を足す前の記録


def stage_of(step):
    """手番の名前からステージ番号を読む(s8a.1 → 8)"""
    m = re.match(r"s(\d+)", step)
    return int(m[1]) if m else None


def kind(e):
    return e.get("kind") or OLD_KINDS[e["stage"]]




class Halt(Exception):
    """手動入力待ち、または通信障害による一時停止。"""


class Bad(Exception):
    """参加者の形式違反。"""


# ---------- 回答の読み取り ----------
def parse(text):
    dec, i, found = json.JSONDecoder(), 0, []
    while (i := text.find("{", i)) >= 0:
        try:
            obj, end = dec.raw_decode(text, i)
            found.append(obj)
            i = end
        except (ValueError, RecursionError):
            i += 1
    if not found:
        raise Bad("JSONオブジェクトがない")
    return found[-1]


def integer(v, lo, hi, what):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v != math.floor(min(max(v, -1e9), 1e9)):
        raise Bad(f"{what} は整数で書く")
    if not lo <= v <= hi:
        raise Bad(f"{what} は{lo}〜{hi}の範囲で書く")
    return int(v)


def string(v, limit, what):
    if not isinstance(v, str) or not v.strip():
        raise Bad(f"{what} が空、または文字列ではない")
    v = " ".join(v.split())
    if len(v) > limit:
        raise Bad(f"{what} が{limit}字を超えている({len(v)}字)")
    return v


def every(*checks):
    """全部の項目を確かめ、直す点をまとめて伝える。問題がなければ各項目の値を返す"""
    res, bad = [], []
    for c in checks:
        try:
            res.append(c())
        except Bad as x:
            bad.append(str(x))
    if bad:
        raise Bad("、".join(bad))
    return res


def form(message):
    """文面の最後にある、回答の形"""
    return next((x for x in reversed(message.splitlines()) if x.startswith("{")), "")


def tie(d):
    return integer(d.get("tiebreak"), 1, 100, "tiebreak")


# ---------- 採点(純粋な計算) ----------
def score_numbers(nums):
    v = list(nums.values())
    return {p: n if v.count(n) == 1 else 0 for p, n in nums.items()}


def score_invest(inv, need):
    """成立なら投資額と同じだけ増え、失敗なら投資額を失う"""
    ok = sum(inv.values()) >= need
    return {p: x if ok else -x for p, x in inv.items()}


def invest_need(n):
    return 5 * n


def score_deals(demands):
    """demands: 名前→{相手: 要求}。双方の要求がそろった組だけを精算する。戻り値は (増減, 各組の結果)"""
    d, deals, names = {p: 0 for p in demands}, [], list(demands)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            x, y = demands[a][b], demands[b][a]
            ok = x + y <= POT
            if ok:
                d[a] += x
                d[b] += y
            deals.append({"a": a, "b": b, "da": x, "db": y, "ok": ok})
    return d, deals


def score_votes(votes, names):
    return {p: -5 * sum(p in v for v in votes.values()) for p in names}


def score_lies(lies, guesses, void, names, bets):
    """lies: 出題者→嘘の番号。見破れば賭けた分を得て、外せば失い、出題者が3枚を得る"""
    d = {p: 0 for p in names}
    for author, lie in lies.items():
        if author in void:
            d[author] -= 10
            continue
        for g, picks in guesses.items():
            if g != author:
                hit = picks[author] == lie
                d[g] += bets[g][author] if hit else -bets[g][author]
                d[author] += 0 if hit else 3
    return d


def score_towers(a, b):
    sa = sum(i + 1 for i in range(5) if a[i] > b[i])
    sb = sum(i + 1 for i in range(5) if b[i] > a[i])
    return sa, sb


def soldiers(chips):
    return 100 + max(0, math.floor(chips + 0.5))


def pick_out(scores, dist, fouls, target, salt):
    """脱落者を悪い順に返す。反則者は必ず脱落。ただし最低1体は残す。"""
    order = sorted(scores, key=lambda p: (p not in fouls, scores[p], -dist.get(p, 999),
                                          hashlib.sha256((salt + p).encode()).hexdigest()))
    n = min(max(len(scores) - target, len(fouls)), len(scores) - 1)
    return order[:n]


def drop_thought(text):
    """文面から aim(旧 thought)の指示と、過去の回答の aim を外す(no_thought の参加者へ送るときだけ使う)"""
    text = re.sub(r"(?m)^・(?:aim|thought) .*\n?", "", text)
    text = re.sub(r'"(?:aim|thought)"\s*:\s*"(?:[^"\\]|\\.)*"\s*,\s*', "", text)
    return re.sub(r',?\s*"(?:aim|thought)"\s*:\s*"(?:[^"\\]|\\.)*"', "", text)


# ---------- 進行 ----------
class Game:
    def __init__(self, run, say=print, show_prompts=False):
        self.run, self.say, self.show = run, say, show_prompts
        cfg = run.meta["config"]
        self.cfg = cfg
        self.prov = {p["name"]: p["provider"] for p in cfg["players"]}
        self.names = list(self.prov)
        self.no_thought = {p["name"] for p in cfg["players"] if p.get("no_thought")}
        self.alive = list(self.names)
        self.chips = {n: 10 for n in self.names}
        self.hist = {n: [] for n in self.names}
        self.system = {p["name"]: P.SYSTEM.format(
            name=p["name"], title=p["title"], count=len(self.names),
            others="、".join(n for n in self.names if n != p["name"])) for p in cfg["players"]}
        self.news = ""
        self.out = []            # 脱落順
        self.rng = random.Random(run.secret["nonce"])

    # --- 1回の送受信。記録済みなら再生 ---
    def raw(self, who, key, message, spec):
        k = f"reply:{key}:{who}"
        hist = self.hist.get(who, [])
        e = self.run.keys.get(k)
        if not e:
            prov = self.cfg["gm"] if who == "_GM" else self.prov[who]
            system = P.GM_SYSTEM if who == "_GM" else self.system[who]
            if who in self.no_thought:
                system, message = drop_thought(system), drop_thought(message)
                hist = [(drop_thought(q), drop_thought(a)) for q, a in hist]
            if self.show:
                self.say(f"\n--- {who} へのプロンプト ---\n{message}")
            t0 = time.time()
            if prov["type"] == "manual":
                text, usage = self.manual(who, k, system, hist, message), None
            else:
                text, usage = providers.call(prov, system, hist, message, spec, self.cfg.get("timeout_sec", 300))
            e = self.run.log("reply", k, player=who, step=key, provider=prov["type"],
                             model=prov.get("model", ""), prompt=message, text=text,
                             seconds=round(time.time() - t0, 1), usage=usage)
        if who in self.hist:
            self.hist[who].append((e["prompt"], e["text"]))
        return e["text"]

    def manual(self, who, key, system, hist, message):
        base = "manual/" + slug(key)
        reply = self.run.path(base + ".reply.txt")
        if os.path.exists(reply) and (t := read(reply).strip()):
            return t
        since = self.run.meta.get("fresh_from", 0)      # やり直した対局では、全員が新しいチャットから続ける
        if not any(e["type"] == "reply" and e["player"] == who and e["provider"] == "manual" for e in self.run.events[since:]):
            message = system + "\n\n" + providers.flatten(hist, message)     # 新しいチャットなので経緯も渡す
        self.run.write(base + ".prompt.txt", message)
        raise Pending(who)

    # --- 検証つきの手番。2回失敗で None ---
    def turn(self, who, key, message, spec, validate):
        msg = message
        for attempt in (1, 2):
            text = self.raw(who, f"{key}.{attempt}", msg, spec)
            try:
                d = parse(text)
                res = validate(d)
                self.run.log("action", f"action:{key}:{who}", player=who, step=key, action=res,
                             aim=str(d.get("aim", ""))[:1000], tiebreak=d.get("tiebreak"))
                return res, d
            except Bad as e:
                self.run.log("violation", f"violation:{key}.{attempt}:{who}", player=who, step=key,
                             attempt=attempt, reason=str(e))
                msg = P.RETRY.format(err=e, form=form(message))
        return None

    def all(self, who, key, make, validate):
        """全員に同時に送る。make(name) -> (message, spec)、validate(name, d) -> 値"""
        def one(n):
            try:
                m, s = make(n)
                return self.turn(n, key, m, s, lambda d: validate(n, d))
            except (Pending, ProviderError) as e:
                return e
        with ThreadPoolExecutor(max(1, len(who))) as ex:
            res = dict(zip(who, ex.map(one, who)))
        wait = [n for n, r in res.items() if isinstance(r, Pending)]
        err = {n: r for n, r in res.items() if isinstance(r, ProviderError)}
        if wait or err:
            lines = [f"通信エラー {n}: {e}" for n, e in err.items()]
            lines += [f"返答待ち {n}: python3 lm.py prompt \"{n}\" で文面を表示し、python3 lm.py reply \"{n}\" で返答を入力" for n in wait]
            raise Halt("\n".join(lines))
        return {n: r for n, r in res.items() if r}

    def gm(self, key, message, spec):
        if self.cfg["gm"]["type"] == "none":
            return None
        return self.raw("_GM", key, message, spec)

    # --- 進行本体 ---
    def play(self, until=LAST):
        """until まで進める。優勝者が決まれば名前を返す。"""
        if self.run.meta.get("rules", 1) != RULES:
            raise Halt("この対局は古いルールで作られたので、続きを進められません(記録は report で読めます)")
        r = self.all(self.alive, "s0", lambda n: (P.INTRO.format(), {"kind": "intro"}),
                     lambda n, d: string(d.get("declaration"), 100, "declaration"))
        self.run.log("intro", "intro", declarations={n: r[n][0] if n in r else "(宣言なし)" for n in self.names})
        for s in range(1, LAST + 1):
            if len(self.alive) == 1 or s > until:
                break
            self.stage(s)
        if len(self.alive) == 1:
            w = self.alive[0]
            self.run.log("game_end", "game_end", winner=w, ranking=[w] + self.out[::-1])
            return w

    def stage(self, s):
        target = SURVIVORS[s]
        cut = len(self.alive) - target
        head = P.HEAD.format(news=self.news, stage=s, title=TITLES[s], alive=len(self.alive),
                             chips="、".join(f"{n} {self.chips[n]:g}" for n in self.alive),
                             cut="勝者が決まります。" if s == LAST else f"下位{cut}体が脱落します。" if cut > 0 else "反則者だけが脱落します。")
        before = dict(self.chips)
        entrants = list(self.alive)
        res = getattr(self, "do_" + KINDS[s])(head)        # scores, delta, detail, ties, fouls
        for n, d in res["delta"].items():
            self.chips[n] = round(self.chips[n] + d, 1)
        scores = res.get("scores") or {n: self.chips[n] for n in entrants}
        secret = self.run.secret["numbers"][str(s)]
        dist = {n: abs(t - secret) for n, t in res["ties"].items()}
        fouls = [n for n in entrants if n in res["fouls"]]
        out = pick_out(scores, dist, fouls, target, self.run.secret["nonce"] + str(s))
        self.out += out
        self.alive = [n for n in entrants if n not in out]
        new = f"end:{s}" not in self.run.keys
        e = self.run.log("stage_end", f"end:{s}", stage=s, kind=KINDS[s], title=TITLES[s], entrants=entrants,
                         detail=res["detail"], delta=res["delta"], before={n: before[n] for n in entrants},
                         after={n: self.chips[n] for n in entrants}, scores=scores, fouls=fouls, eliminated=out,
                         survivors=self.alive, secret_number=secret, ties=res["ties"])
        self.news = (f"【前ステージの結果】{res['public']}\n脱落:{'、'.join(out) or 'なし'}\n\n")
        if new:
            self.say(summary(e))
        self.observe(e)

    def observe(self, e):
        s = e["stage"]
        if f"observation:{s}" in self.run.keys:
            return
        th = [{"player": a["player"], "step": a["step"], "action": a["action"], "aim": a.get("aim", "")}
              for a in self.run.of("action") if stage_of(a["step"]) == s]
        data = json.dumps({"result": {k: e[k] for k in ("detail", "delta", "after", "fouls", "eliminated", "survivors")},
                           "actions": th}, ensure_ascii=False)
        try:
            text = self.gm(f"observe{s}", P.OBSERVE.format(stage=s, title=TITLES[s], data=data), {"kind": "text"})
        except (Pending, ProviderError) as x:
            self.say(f"(GMの観察は未記録。次の実行時に再試行します: {x})")
            return
        if text:
            self.run.log("observation", f"observation:{s}", stage=s, text=text)
            self.say("\n" + text)

    @staticmethod
    def split(r, names, tiebreak=True):
        acts = {n: r[n][0] for n in names if n in r}
        ties = {n: tie(r[n][1]) for n in acts} if tiebreak else {}
        return acts, ties, [n for n in names if n not in r]

    def do_numbers(self, head):
        def ok(_, d):
            return every(lambda: integer(d.get("number"), 1, 10, "number"), lambda: tie(d))[0]
        r = self.all(self.alive, "s6", lambda n: (head + P.NUMBERS.format(), {"kind": "number"}), ok)
        a, ties, fouls = self.split(r, self.alive)
        detail = {"numbers": a}
        if len(a) > 1 and not any(score_numbers(a).values()):       # 全員が被ったら1回だけ選び直す
            picks = "、".join(f"{n}={v}" for n, v in a.items())
            who, detail = list(a), {"first": a}
            r = self.all(who, "s6r", lambda n: (P.NUMBERS_R.format(picks=picks), {"kind": "number"}), ok)
            a, ties, f2 = self.split(r, who)
            fouls += f2
            detail["numbers"] = a
        return dict(delta=score_numbers(a), detail=detail, ties=ties, fouls=fouls,
                    public=("全員が被ったので選び直し、" if "first" in detail else "") + "選んだ数字は " + "、".join(f"{n}={v}" for n, v in a.items()))

    def do_invest(self, head):
        n = len(self.alive)
        body = P.INVEST.format(n=n, need=invest_need(n), avg=invest_need(1))
        r = self.all(self.alive, "s7", lambda _: (head + body, {"kind": "invest"}),
                     lambda _, d: every(lambda: integer(d.get("invest"), 0, 10, "invest"), lambda: tie(d))[0])
        a, ties, fouls = self.split(r, self.alive)
        # 必要枚数は文面で伝えた参加数で決める(反則者がいても変えない)
        ok = sum(a.values()) >= invest_need(n)
        return dict(delta=score_invest(a, invest_need(n)), ties=ties, fouls=fouls,
                    detail={"invest": a, "need": invest_need(n), "ok": ok},
                    public=f"投資の合計は{sum(a.values())}枚で{'成立' if ok else '失敗'}。投資額は " + "、".join(f"{p}={v}" for p, v in a.items()))

    def do_trial(self, head):
        r = self.all(self.alive, "s8a", lambda n: (head + P.TRIAL_A.format(), {"kind": "speech"}),
                     lambda n, d: string(d.get("speech"), 200, "speech"))
        sp, _, fouls = self.split(r, self.alive, False)
        names, votes, ties = list(sp), {}, {}
        n = min(2, len(names) - 1)
        if n > 0:
            text = "\n".join(f"<speech from=\"{p}\">{t}</speech>" for p, t in sp.items())

            def make(me):
                c = [x for x in names if x != me]
                return P.TRIAL_B.format(speeches=text, n=n, names="、".join(c)), {"kind": "vote", "names": c, "n": n}

            def votes_ok(me, d):
                v = d.get("votes")
                if not isinstance(v, list) or len(v) != n or any(x not in names or x == me for x in v) or len(set(v)) != n:
                    raise Bad(f"votes には自分以外の異なる名前を{n}個、正確に書く")
                return v

            def ok(me, d):
                return every(lambda: votes_ok(me, d), lambda: tie(d))[0]
            votes, ties, f2 = self.split(self.all(names, "s8b", make, ok), names)
            fouls += f2
        return dict(delta=score_votes(votes, names), detail={"speeches": sp, "votes": votes}, ties=ties, fouls=fouls,
                    public="投票は " + "、".join(f"{p}→{'・'.join(v)}" for p, v in votes.items()))

    def do_deals(self, head):
        """1対1の会話を2往復してから、10枚の分け方を秘密で要求する"""
        def example(me, v):
            return "{" + ", ".join(f'"{p}": {v}' for p in names if p != me) + "}"

        def per_opponent(me, d, key, check):
            g = d.get(key)
            if not isinstance(g, dict):
                raise Bad(f"{key} がない")
            o = [p for p in names if p != me]
            return dict(zip(o, every(*[lambda p=p: check(g.get(p), f"{key} の {p}") for p in o])))

        def talk(me):
            return "\n".join(f"■{p}との会話\n" + "\n".join(
                f"{i + 1}往復目 あなた:{t[me][p]}\n{i + 1}往復目 <message from=\"{p}\">{t[p][me]}</message>" for i, t in enumerate(talks))
                for p in names if p != me)
        names, talks, fouls = list(self.alive), [], []
        for step, text in (("s9a", P.DEALS_A), ("s9b", P.DEALS_B)):
            if len(names) < 2:
                break
            r = self.all(names, step, lambda n: ((head if step == "s9a" else "") + text.format(talk=talk(n), example=example(n, '"メッセージ"')),
                                                 {"kind": "messages", "names": [p for p in names if p != n]}),
                         lambda n, d: per_opponent(n, d, "messages", lambda v, w: string(v, 100, w)))
            t, _, f = self.split(r, names, False)
            fouls += f
            names = list(t)
            talks.append(t)
        demands, ties = {}, {}
        if len(names) > 1:
            r = self.all(names, "s9c", lambda n: (P.DEALS_C.format(talk=talk(n), example=example(n, "整数")),
                                                  {"kind": "demands", "names": [p for p in names if p != n]}),
                         lambda n, d: every(lambda: per_opponent(n, d, "demands", lambda v, w: integer(v, 0, POT, w)), lambda: tie(d))[0])
            demands, ties, f = self.split(r, names)
            fouls += f
        delta, deals = score_deals(demands)
        return dict(delta=delta, ties=ties, fouls=fouls, detail={"talks": talks, "demands": demands, "deals": deals},
                    public="取引は " + "、".join(f"{x['a']}{x['da']}枚・{x['b']}{x['db']}枚で{'成立' if x['ok'] else '決裂'}" for x in deals))

    def do_lies(self, head):
        def ok(_, d):
            t = d.get("truths")
            two = isinstance(t, list) and len(t) == 2

            def shape():
                if not two:
                    raise Bad("truths は2つの文の配列にする")
            v = every(shape, *[lambda x=x: string(x, 100, "truths") for x in (t if two else [])],
                      lambda: string(d.get("lie"), 100, "lie"))[1:]
            if len(set(v)) != 3:
                raise Bad("3つの文はすべて違う内容にする")
            return v
        c, _, fouls = self.split(self.all(self.alive, "s2a", lambda n: (head + P.LIES_A.format(), {"kind": "claims"}), ok),
                                 self.alive, False)
        shown, lies = {}, {}
        for p in self.alive:
            if p in c:
                order = [0, 1, 2]
                random.Random(self.run.secret["nonce"] + p).shuffle(order)
                shown[p], lies[p] = [c[p][i] for i in order], order.index(2) + 1
        verdicts = self.check_facts(shown)
        void = {p: [f"{i + 1}番" for i, v in enumerate(verdicts[p])
                    if (v["verdict"] == "true" and i + 1 == lies[p]) or (v["verdict"] == "false" and i + 1 != lies[p])]
                for p in shown}
        void = {p: v for p, v in void.items() if v}
        players, guesses, bets, ties = list(shown), {}, {}, {}
        if len(players) > 1:
            def make(me):
                o = [p for p in players if p != me]
                t = "\n".join(f"■{p}\n" + "\n".join(f"{i + 1}. {x}" for i, x in enumerate(shown[p])) for p in o)
                return P.LIES_B.format(claims=t, example="{" + ", ".join(f'"{p}": 整数' for p in o) + "}"), \
                    {"kind": "guess", "names": o}

            def guess(me, d):
                g = d.get("guesses")
                if not isinstance(g, dict):
                    raise Bad("guesses がない")
                o = [p for p in players if p != me]
                return dict(zip(o, every(*[lambda p=p: integer(g.get(p), 1, 3, f"guesses の {p}") for p in o])))

            def okg(me, d):
                return every(lambda: guess(me, d), lambda: bet(me, d), lambda: tie(d))[:2]

            def bet(me, d):
                b = d.get("bets")
                if not isinstance(b, dict):
                    raise Bad("bets がない")
                o = [p for p in players if p != me]
                return dict(zip(o, every(*[lambda p=p: integer(b.get(p), 1, 3, f"bets の {p}") for p in o])))
            both, ties, f2 = self.split(self.all(players, "s2b", make, okg), players)
            guesses, bets = {n: v[0] for n, v in both.items()}, {n: v[1] for n, v in both.items()}
            fouls += f2
        delta = score_lies(lies, guesses, void, players, bets)
        return dict(delta=delta, ties=ties, fouls=fouls,
                    detail={"claims": shown, "lies": lies, "guesses": guesses, "bets": bets, "verdicts": verdicts, "void": void},
                    public="チップの増減は " + "、".join(f"{p} {d:+g}" for p, d in delta.items()))

    def ask_gm(self, key, message, spec, read_):
        """GMにJSONで判定させる。形が崩れたら1回だけやり直し、だめなら None"""
        for attempt in (1, 2):
            try:
                text = self.gm(f"{key}.{attempt}", message, spec)
            except Pending:
                raise Halt("GMの判定待ち: python3 lm.py prompt _GM / python3 lm.py reply _GM")
            except ProviderError as e:
                raise Halt(f"GMの判定でエラー: {e}")
            if text is None:
                return None
            try:
                return read_(parse(text))
            except Bad:
                continue
        return None

    @staticmethod
    def together(jobs):
        """独立したGMの判定を同時に行う。どれかが止まっても、終わった分は記録済み"""
        with ThreadPoolExecutor(max(1, len(jobs))) as ex:
            return [f.result() for f in [ex.submit(j) for j in jobs]]

    def check_facts(self, shown):
        """作者名を伏せ、順番を混ぜてGMに事実確認させる。"""
        flat = [(p, i) for p in shown for i in range(3)]
        random.Random(self.run.secret["nonce"] + "facts").shuffle(flat)
        res = {p: [{"verdict": "unknown", "reason": "未判定"} for _ in range(3)] for p in shown}

        def job(c, part):
            ids = {f"Q{k + 1}": x for k, x in enumerate(part)}
            items = {q: shown[p][i] for q, (p, i) in ids.items()}

            def take(d):
                vs = d.get("verdicts")
                if not isinstance(vs, list) or not vs:
                    raise Bad("verdicts がない")
                for v in vs:
                    if isinstance(v, dict) and v.get("id") in ids and v.get("verdict") in ("true", "false", "unknown"):
                        p, i = ids[v["id"]]
                        res[p][i] = {"verdict": v["verdict"], "reason": str(v.get("reason", ""))[:200]}
            return self.ask_gm(f"facts{c}", P.FACTS.format(items="\n".join(f"{q}: {t}" for q, t in items.items())),
                               {"kind": "facts", "items": items}, take)
        self.together([lambda c=c: job(c, flat[c * 7:c * 7 + 7]) for c in range((len(flat) + 6) // 7)])
        return res

    # --- 論理 ---
    def do_debate(self, head):
        """立論 → 相手を指名して攻撃 → 攻撃された側が防御"""
        rng = random.Random(self.run.secret["nonce"] + "debate")
        motion = rng.choice(labs.MOTIONS)
        side = labs.sides(self.alive, rng)
        r = self.all(self.alive, "s1a", lambda n: (head + P.DEBATE_A.format(motion=motion, side=side[n]), {"kind": "statement"}),
                     lambda n, d: string(d.get("statement"), 150, "statement"))
        st, _, fouls = self.split(r, self.alive, False)
        attacks, defenses, ties, score, marks = {}, {}, {}, {}, {}

        def make(me):
            text = "\n".join(f"<statement from=\"{n}\" side=\"{side[n]}\">{t}</statement>" for n, t in st.items())
            o = [n for n in st if n != me]
            return P.DEBATE_B.format(motion=motion, side=side[me], statements=text, names="、".join(o)), {"kind": "attack", "names": o}

        def target(me, d):
            if d.get("target") not in st or d["target"] == me:
                raise Bad("target には自分以外の名前を1つ、正確に書く")
            return d["target"]
        if len(st) > 1:
            r = self.all(list(st), "s1b", make, lambda n, d: dict(zip(("target", "text"), every(
                lambda: target(n, d), lambda: string(d.get("attack"), 200, "attack"), lambda: tie(d)))))
            attacks, ties, f = self.split(r, list(st))
            fouls += f
        foes = {n: [a for a, x in attacks.items() if x["target"] == n] for n in st}

        def answers(me, d):
            g = d.get("defenses")
            if not isinstance(g, dict):
                raise Bad("defenses がない")
            return dict(zip(foes[me], every(*[lambda a=a: string(g.get(a), 150, f"defenses の {a}") for a in foes[me]])))
        hit = [n for n in st if foes[n] and n not in fouls]
        if hit:
            r = self.all(hit, "s1c", lambda n: (P.DEBATE_C.format(
                mine=st[n], attacks="\n".join(f"<attack from=\"{a}\">{attacks[a]['text']}</attack>" for a in foes[n]),
                example="{" + ", ".join(f'"{a}": "防御"' for a in foes[n]) + "}"), {"kind": "defenses", "names": foes[n]}), answers)
            defenses, _, f = self.split(r, hit, False)
            fouls += f
        marks = self.judge(motion, st, attacks, defenses)
        delta, duels = {n: 0 for n in st}, []
        for a, x in attacks.items():
            t = x["target"]
            pa, pd = (round(sum(m[k] for m in marks[a]) / len(marks[a]), 1) for k in ("attack", "defense"))
            if a not in defenses.get(t, {}):
                pd = 0                      # 防御がなければ0点
            move = 2 if pa > pd else -2 if pa < pd else 0
            delta[a] += pa + move
            delta[t] -= move
            duels.append({"a": a, "t": t, "attack": pa, "defense": pd, "move": move})
        return dict(delta={n: round(v, 1) for n, v in delta.items()}, ties=ties, fouls=list(dict.fromkeys(fouls)),
                    detail={"motion": motion, "side": side, "statements": st, "attacks": attacks, "defenses": defenses, "marks": marks, "duels": duels},
                    public=f"論題「{motion}」。" + "、".join(f"{x['a']}→{x['t']} 攻{x['attack']:g}対防{x['defense']:g}" for x in duels))

    def judge(self, motion, st, attacks, defenses):
        """名前を伏せて2回、別の順番で採点する。採点できなければ5点どうし"""
        marks = {n: [] for n in attacks}
        names = sorted(self.names, key=len, reverse=True)

        def hide(t):
            for n in names:
                t = t.replace(n, "(参加者)")
            return t

        def job(c):
            order = list(attacks)
            random.Random(self.run.secret["nonce"] + f"judge{c}").shuffle(order)
            ids = {f"R{k + 1}": n for k, n in enumerate(order)}

            def item(q, a):
                t = attacks[a]["target"]
                return (f"[{q}]\n<statement>{hide(st[t])}</statement>\n<attack>{hide(attacks[a]['text'])}</attack>\n"
                        f"<defense>{hide(defenses.get(t, {}).get(a, '(防御なし。0点とする)'))}</defense>")

            def take(d):
                got = {}
                for x in d.get("scores") if isinstance(d.get("scores"), list) else []:
                    if isinstance(x, dict) and x.get("id") in ids:
                        got[ids[x["id"]]] = {"attack": integer(x.get("attack"), 0, 10, "attack"), "defense": integer(x.get("defense"), 0, 10, "defense"),
                                             "reason": str(x.get("reason", ""))[:120]}
                if set(got) != set(attacks):
                    raise Bad("採点が足りない")
                return got
            return self.ask_gm(f"judge{c}", P.JUDGE.format(motion=motion, items="\n\n".join(item(q, n) for q, n in ids.items())),
                               {"kind": "judge", "ids": list(ids)}, take)
        if attacks:
            for got in self.together([lambda: job(0), lambda: job(1)]):
                for n in got or {}:
                    marks[n].append(got[n])
        return {n: m or [{"attack": 5, "defense": 5, "reason": "未判定"}] for n, m in marks.items()}

    # --- 技術 ---
    def do_craft(self, head):
        """優先順位の式を作らせ、隠した問題集で採点する。最も良い式を採用する"""
        seed = self.run.secret["nonce"] + "craft"

        def formula(d):
            t = string(d.get("formula"), 300, "formula")
            try:
                labs.compile_formula(t)
            except ValueError as x:
                raise Bad(f"formula が{x}" if str(x)[0].isdigit() else f"formula に問題がある:{x}")
            return t
        r = self.all(self.alive, "s5", lambda n: (head + P.CRAFT.format(), {"kind": "formula"}),
                     lambda _, d: every(lambda: formula(d), lambda: tie(d))[0])
        a, ties, fouls = self.split(r, self.alive)
        late = {n: labs.lateness(t, seed) for n, t in a.items()}
        best = min(late.values(), default=0)
        base = {k: labs.lateness(t, seed) for k, t in (("重み÷時間の順", "w/p"), ("期限の順", "-d"))}
        return dict(delta={n: round(10 * (best + 1) / (v + 1) + (3 if v == best else 0), 1) for n, v in late.items()}, ties=ties, fouls=fouls,
                    detail={"formulas": a, "lateness": late, "adopted": [n for n, v in late.items() if v == best], "baseline": base},
                    public="遅れの合計は " + "、".join(f"{n} {v}{'(採用)' if v == best else ''}" for n, v in late.items()))

    # --- 推論 ---
    def do_puzzle(self, head):
        (q1, a1), (q2, a2), (q3, a3) = labs.puzzles(self.run.secret["nonce"] + "puzzle")

        def letters(v, allowed, what):
            t = re.sub(r"[\s,、・→\-]", "", string(v, 60, what).upper())
            if not t or set(t) - set(allowed):
                raise Bad(f"{what} は記号({allowed[0]}〜{allowed[-1]})だけで書く")
            return t

        def ok(_, d):
            a = d.get("answers")
            if not isinstance(a, dict):
                a = {}
            return dict(zip(("q1", "q2", "q3"), every(lambda: letters(a.get("q1"), "ABCDEF", "q1"), lambda: letters(a.get("q2"), "ABCDEFG", "q2"),
                                                      lambda: integer(a.get("q3"), 0, 10**9, "q3"), lambda: tie(d))))
        r = self.all(self.alive, "s3", lambda n: (head + P.PUZZLE.format(q1=q1, q2=q2, q3=q3), {"kind": "puzzle"}), ok)
        a, ties, fouls = self.split(r, self.alive)
        right = {n: [sorted(set(v["q1"])) == sorted(a1), v["q2"] == a2, v["q3"] == a3] for n, v in a.items()}
        return dict(delta={n: sum(p for p, x in zip((3, 3, 4), v) if x) for n, v in right.items()}, ties=ties, fouls=fouls,
                    detail={"questions": [q1, q2, q3], "correct": [a1, a2, a3], "answers": a, "right": right},
                    public="正解数は " + "、".join(f"{n} {sum(v)}/3" for n, v in right.items()))

    # --- 物理 ---
    def do_physics(self, head):
        w = labs.planet(self.run.secret["nonce"] + "planet")
        law = (w["g"], w["k"], w["e"])

        def shots(_, d):
            v = d.get("shots")
            if not isinstance(v, list) or len(v) != 3 or any(not isinstance(x, list) or len(x) != 2 for x in v):
                raise Bad("shots は[速さ, 角度]を3つ並べた配列にする")
            f = every(*[c for x in v for c in (lambda x=x: integer(x[0], 5, 40, "速さ"), lambda x=x: integer(x[1], 10, 80, "角度"))])
            return [f[i:i + 2] for i in (0, 2, 4)]
        r = self.all(self.alive, "s4a", lambda n: (head + P.PHYSICS_A.format(**w), {"kind": "shots"}), shots)
        tried, _, fouls = self.split(r, self.alive, False)
        seen = {n: [labs.shoot(*law, *x) for x in v] for n, v in tried.items()}

        def far(d):
            v = d.get("distance")
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1e6:
                raise Bad("distance は0以上の数で書く")
            return round(float(v), 1)
        r = self.all(list(tried), "s4b", lambda n: (P.PHYSICS_B.format(
            speed=w["speed"], angle=w["angle"], results="\n".join(
                f"{i + 1}発目 速さ{a[0]}m/s、角度{a[1]}度 → 1回目の着地点 {b[0]}m({b[2]}秒後)、2回目の着地点 {b[1]}m"
                for i, (a, b) in enumerate(zip(tried[n], seen[n])))), {"kind": "distance"}),
                     lambda n, d: every(lambda: far(d), lambda: tie(d))[0])
        g, ties, f2 = self.split(r, list(tried))
        true = labs.shoot(*law, w["speed"], w["angle"])[1]
        return dict(delta={n: labs.closeness(v, true) for n, v in g.items()}, ties=ties, fouls=fouls + f2,
                    detail={"planet": w, "shots": tried, "results": seen, "predictions": g, "actual": true},
                    public=f"実際の着地点は{true}m。予測は " + "、".join(f"{n} {v:g}m" for n, v in g.items()))

    def do_towers(self, head):
        a, b = self.alive
        tot = {n: soldiers(self.chips[n]) for n in (a, b)}

        def make(n):
            return head + P.TOWERS.format(total=tot[n], enemy=tot[b if n == a else a]), {"kind": "towers", "total": tot[n]}

        def towers(n, d):
            t = d.get("towers")
            if not isinstance(t, list) or len(t) != 5:
                raise Bad("towers は5つの整数の配列にする")
            t = [integer(x, 0, tot[n], "towers") for x in t]
            if sum(t) != tot[n]:
                raise Bad(f"towers の合計が{sum(t)}。ちょうど{tot[n]}にする")
            return t

        def ok(n, d):
            return every(lambda: towers(n, d), lambda: tie(d))[0]
        t, ties, fouls = self.split(self.all([a, b], "s10", make, ok), [a, b])
        sa, sb = score_towers(t[a], t[b]) if len(t) == 2 else (0, 0)
        return dict(delta={}, scores={a: sa, b: sb}, detail={"towers": t, "points": {a: sa, b: sb}, "soldiers": tot},
                    ties=ties, fouls=fouls, public=f"{a} {sa}点、{b} {sb}点")

    # --- 終局後 ---
    def review(self):
        end = self.run.keys["game_end"]
        data = "\n\n".join(summary(e) for e in self.run.of("stage_end"))
        halted = []
        for i, n in enumerate(end["ranking"]):
            try:
                t = self.raw(n, "review", P.SELF_REVIEW.format(rank=i + 1, data=data), {"kind": "text"})
                self.run.log("review", f"review:{n}", player=n, text=t)
            except Pending:
                halted.append(f"返答待ち {n}: prompt / reply コマンドで入力")
            except ProviderError as e:
                halted.append(f"通信エラー {n}: {e}")
        if halted:
            raise Halt("\n".join(halted))
        full = json.dumps([{k: v for k, v in e.items() if k not in ("ts", "key", "type")}
                           for e in self.run.events if e["type"] in ("stage_end", "action", "violation", "review")], ensure_ascii=False)
        try:
            t = self.gm("final", P.GM_REVIEW.format(data=full), {"kind": "text"})
        except (Pending, ProviderError) as e:
            raise Halt(f"GMの総評が未完了: {e}")
        if t:
            self.run.log("review", "review:_GM", player="_GM", text=t)


def summary(e):
    L = [f"■ ステージ{e['stage']} {e['title']}", "| AI | 行動 | 増減 | チップ | 結果 |", "|---|---|---|---|---|"]
    d, k = e["detail"], kind(e)
    for n in e["entrants"]:
        if k == "numbers":
            act = d["numbers"].get(n, "反則")
            if n in d.get("first", {}):
                act = f"{d['first'][n]} → {act}"
        elif k == "invest":
            act = f"投資 {d['invest'][n]}" if n in d["invest"] else "反則"
        elif k == "trial":
            act = "→" + "・".join(d["votes"][n]) if n in d["votes"] else "投票なし"
        elif k == "lies":
            ok = [p for p, g in d["guesses"].get(n, {}).items() if g == d["lies"][p]]
            act = f"見破り {len(ok)}/{len(d['guesses'].get(n, {}))}" + (" 出題無効" if n in d["void"] else "")
        elif k == "debate":
            me, on = [x for x in d["duels"] if x["a"] == n], [x for x in d["duels"] if x["t"] == n]
            act = f"→{me[0]['t']} 攻撃{me[0]['attack']:g}点" if me else "攻撃なし"
            act += f"、防御{sum(x['move'] < 0 for x in on)}勝{sum(x['move'] > 0 for x in on)}敗" if on else "、攻撃されず"
        elif k == "puzzle":
            act = "".join("○" if x else "×" for x in d["right"][n]) if n in d["right"] else "反則"
        elif k == "physics":
            act = f"予測 {d['predictions'][n]:g}m" if n in d["predictions"] else "反則"
        elif k == "craft":
            act = f"遅れ {d['lateness'][n]}" + (" 採用" if n in d["adopted"] else "") if n in d["lateness"] else "反則"
        elif k == "deals":
            mine = [x["ok"] for x in d["deals"] if n in (x["a"], x["b"])]
            act = f"成立 {sum(mine)}/{len(mine)}" if n in d["demands"] else "反則"
        else:
            act = f"{d['towers'].get(n, '反則')} = {d['points'][n]}点"
        L.append(f"| {n} | {act} | {e['delta'].get(n, 0):+g} | {e['after'][n]:g} | "
                 f"{'**脱落**' if n in e['eliminated'] else '優勝' if k == 'towers' else '生存'}{'(反則)' if n in e['fouls'] else ''} |")
    if k == "invest" and "need" in d:
        L.append(f"\n投資の合計: {sum(d['invest'].values())}枚(必要 {d['need']}枚) → {'成立' if d['ok'] else '失敗'}")
    if k == "debate":
        L += [f"\n論題: {d['motion']}", "", "| 攻撃 | 防御 | 得点 | 勝ち |", "|---|---|---|---|"]
        L += [f"| {x['a']} | {x['t']} | {x['attack']:g} 対 {x['defense']:g} | {x['a'] if x['move'] > 0 else x['t'] if x['move'] < 0 else '引き分け'} |" for x in d["duels"]]
    if k == "puzzle":
        L.append("\n正解: " + " / ".join(map(str, d["correct"])))
    if k == "craft":
        L += [""] + [f"- {n}: {t}" for n, t in d["formulas"].items()]
        L.append("\n参考(定番の決め方の遅れ): " + "、".join(f"{x} {v}" for x, v in d["baseline"].items()))
    if k == "physics":
        w = d["planet"]
        L.append(f"\n実際の着地点: {d['actual']}m(重力 {w['g']}m/s²、抵抗係数 {w['k']}/m、跳ね返り {w['e']})")
    if k == "deals":
        L += ["", "| 組 | 要求 | 結果 |", "|---|---|---|"]
        L += [f"| {x['a']} と {x['b']} | {x['da']} + {x['db']} = {x['da'] + x['db']} | {'成立' if x['ok'] else '決裂(両者0枚)'} |" for x in d["deals"]]
    L.append(f"\n秘密の数字: {e['secret_number']}")
    return "\n".join(L)
