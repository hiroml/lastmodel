"""report.md、transcripts/、通算成績を events.jsonl から作り直す。"""
import csv, json, os

from engine import kind, stage_of, summary
from store import RUNS, Run, digest, read, slug


def verify(run):
    return {s: digest(s, n, run.secret["nonce"] + s) == run.meta["commit"][s] for s, n in run.secret["numbers"].items()}


def quote(t):
    return "\n".join("> " + x for x in str(t).splitlines())


def build(run):
    names = [p["name"] for p in run.meta["config"]["players"]]
    end, ends = run.keys.get("game_end"), run.of("stage_end")
    L = [f"# LAST MODEL 対局記録 {run.id}", "", f"開始: {run.meta['created']}", ""]
    L += [f"**優勝: {end['winner']}**", "", "順位: " + " > ".join(end["ranking"]), ""] if end else ["(対局中)", ""]
    L += ["## 参加者", "| AI | 接続 | モデル | 宣戦布告 |", "|---|---|---|---|"]
    dec = run.keys.get("intro", {}).get("declarations", {})
    for p in run.meta["config"]["players"]:
        v = p["provider"]
        L.append(f"| {p['name']} | {v['type']} | {v.get('model') or '既定/不明'} | {dec.get(p['name'], '').replace('|', '/')} |")
    if ends:
        L += ["", "## チップの推移", "| AI | 開始 | " + " | ".join(f"S{e['stage']}" for e in ends) + " |", "|---" * (len(ends) + 2) + "|"]
        L += [f"| {n} | 10 | " + " | ".join(f"{e['after'][n]:g}" if n in e["after"] else "-" for e in ends) + " |" for n in names]
    for e in ends:
        s, d = e["stage"], e["detail"]
        L += ["", "## " + summary(e)[2:], ""]
        if kind(e) == "trial":
            L += ["### 演説"] + [f"- **{p}**: {t}" for p, t in d["speeches"].items()]
        if kind(e) == "debate":
            L += ["### 立論"] + [f"- **{n}** ({d['side'][n]}): {t}" for n, t in d["statements"].items()] + ["", "### 攻防"]
            for x in d["duels"]:
                L.append(f"- **{x['a']} → {x['t']}** (攻撃{x['attack']:g}点、防御{x['defense']:g}点)")
                L.append(f"  - 攻撃: {d['attacks'][x['a']]['text']}")
                L.append(f"  - 防御: {d['defenses'].get(x['t'], {}).get(x['a'], 'なし')}")
                L += [f"  - 採点 攻{m['attack']} 防{m['defense']}: {m['reason']}" for m in d["marks"][x["a"]]]
        if kind(e) == "puzzle":
            L += ["### 問題"] + [quote(q) + f"\n>\n> 正解: {a}\n" for q, a in zip(d["questions"], d["correct"])]
            L += [f"- **{n}**: {a['q1']} / {a['q2']} / {a['q3']}" for n, a in d["answers"].items()]
        if kind(e) == "physics":
            L += ["### 試し撃ち"]
            for n, v in d["shots"].items():
                L += [f"- **{n}** 速さ{a[0]} 角度{a[1]} → {b[0]}m、{b[1]}m({b[2]}秒)" for a, b in zip(v, d["results"][n])]
        if kind(e) == "deals":
            L += ["### 密談"]
            for x in d["deals"]:
                L.append(f"- **{x['a']} と {x['b']}**")
                L += [f"  - {i + 1}往復目 {p}: {t[p][o]}" for i, t in enumerate(d["talks"]) for p, o in ((x["a"], x["b"]), (x["b"], x["a"]))]
        if kind(e) == "lies":
            L += ["### 出題と事実確認"]
            for p, c in d["claims"].items():
                L.append(f"- **{p}**" + (" (出題無効)" if p in d["void"] else ""))
                L += [f"  {i + 1}. {t}{' ←嘘' if i + 1 == d['lies'][p] else ''} [{d['verdicts'][p][i]['verdict']}] {d['verdicts'][p][i]['reason']}"
                      for i, t in enumerate(c)]
        L += ["", "### 狙い(自己申告)"]
        L += [f"- **{a['player']}** ({a['step']}): {' '.join(a.get('aim', a.get('thought', '')).split())}" for a in run.of("action") if stage_of(a["step"]) == s]
        if o := run.keys.get(f"observation:{s}"):
            L += ["", "### GMの観察", quote(o["text"])]
    v = run.of("violation")
    L += ["", "## 形式違反"] + ([f"- {x['player']} {x['step']} {x['attempt']}回目: {x['reason']}" for x in v] or ["なし"])
    if rd := run.keys.get("redo"):
        L += ["", "## やり直し", f"対局 {rd['source']} の、{rd['player']} の {rd['step']} の回答からやり直した。理由: {rd['reason']}"]
    if ch := run.of("prompt_change"):
        L += ["", "## 対局中の文面の変更"] + [f"- {x['ts']} (S{x['after_stage']}終了後) {x['text']}" for x in ch]
    L += ["", "## 応答時間", "| AI | 回数 | 平均秒 |", "|---|---|---|"]
    for n in names:
        r = [x["seconds"] for x in run.of("reply") if x["player"] == n and x["provider"] != "manual"]
        if r:
            L.append(f"| {n} | {len(r)} | {sum(r) / len(r):.1f} |")
    if rv := run.of("review"):
        L += ["", "## レビュー"]
        for x in rv:
            L += [f"### {'GM総評' if x['player'] == '_GM' else x['player'] + ' の振り返り'}", quote(x["text"]), ""]
    for fn, t in (("human_review.md", "主催者レビュー"), ("notes.md", "主催者の観察メモ")):
        if os.path.exists(run.path(fn)):
            L += ["", f"## {t}", quote(read(run.path(fn)))]
    if end:
        L += ["", "## 秘密の数字の検証", "開始時に公開したハッシュとの照合: " + ("すべて一致" if all(verify(run).values()) else "**不一致あり**")]
    run.write("report.md", "\n".join(L) + "\n")
    for n in names + ["_GM"]:
        T = [f"# {n} との全送受信"]
        for x in run.of("reply"):
            if x["player"] == n:
                T += [f"\n## {x['step']} ({x['ts']}, {x['seconds']}秒)", "### 送信", quote(x["prompt"]), "### 返答", quote(x["text"])]
        run.write(f"transcripts/{slug(n)}.md", "\n".join(T) + "\n")


def stats(include_mock=False):
    S = {}
    games = 0
    for rid in sorted(os.listdir(RUNS)) if os.path.isdir(RUNS) else []:
        if not os.path.exists(os.path.join(RUNS, rid, "run.json")):
            continue
        run = Run(rid)
        end = run.keys.get("game_end")
        if not end or (not include_mock and any(p["provider"]["type"] == "mock" for p in run.meta["config"]["players"])):
            continue
        games += 1
        for i, n in enumerate(end["ranking"]):
            a = S.setdefault(n, dict(games=0, wins=0, ranks=[], invest=[], unique=[], votes=[], found=[], fooled=[], deal=[], demand=[], fouls=0))
            a["games"] += 1
            a["wins"] += i == 0
            a["ranks"].append(i + 1)
        for e in run.of("stage_end"):
            d = e["detail"]
            k = kind(e)
            if k == "numbers":
                for n in d["numbers"]: S[n]["unique"].append(e["delta"][n] > 0)
            if k == "invest":
                for n, x in d["invest"].items(): S[n]["invest"].append(x)
            if k == "trial":
                for n in e["delta"]: S[n]["votes"].append(-e["delta"][n] / 5)
            if k == "deals":
                for x in d["deals"]:
                    for n, v in ((x["a"], x["da"]), (x["b"], x["db"])):
                        S[n]["deal"].append(x["ok"])
                        S[n]["demand"].append(v)
            if k == "lies":
                for g, ps in d["guesses"].items():
                    for p, x in ps.items():
                        if p not in d["void"]:
                            S[g]["found"].append(x == d["lies"][p])
                            S[p]["fooled"].append(x != d["lies"][p])
        for x in run.of("violation"):
            S[x["player"]]["fouls"] += 1
    avg = lambda v, pct=False: "-" if not v else f"{100 * sum(v) / len(v):.0f}%" if pct else f"{sum(v) / len(v):.1f}"
    head = ["AI", "対局", "優勝", "平均順位", "S1被りなし率", "平均投資", "平均被投票", "嘘を見抜いた率", "騙せた率", "取引成立率", "平均要求", "形式違反"]
    rows = [[n, a["games"], a["wins"], avg(a["ranks"]), avg(a["unique"], 1), avg(a["invest"]), avg(a["votes"]),
             avg(a["found"], 1), avg(a["fooled"], 1), avg(a["deal"], 1), avg(a["demand"]), a["fouls"]]
            for n, a in sorted(S.items(), key=lambda x: sum(x[1]["ranks"]) / len(x[1]["ranks"]))]
    if rows:
        with open(os.path.join(RUNS, "stats.csv"), "w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows([head] + rows)
    return f"集計対象: {games}局\n" + "\n".join("| " + " | ".join(map(str, r)) + " |" for r in [head, ["---"] * len(head)] + rows)
