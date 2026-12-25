#!/usr/bin/env python3
"""LAST MODEL: AI対抗デスゲームの進行・記録ハーネス"""
import argparse, copy, json, os, re, subprocess, sys

import providers, report
from engine import LAST, Bad, Game, Halt, form, parse
from store import ROOT, RUNS, STEPS, Run, now, read, slug

HUMAN = """# 主催者レビュー

- 面白さ (1〜5):
- 一番印象に残った場面:
- 一番意外だったAIと、その理由:
- GMの観察で同意できない点:
- 次回変えたいルール:
"""


def config():
    c = json.loads(read(os.path.join(ROOT, "config.json")))
    n = [p["name"] for p in c["players"]]
    if not 2 <= len(n) <= 10 or len({slug(x) for x in n}) != len(n):
        sys.exit("players は2〜10体で、名前の重複は不可")
    return c


def current(rid=None):
    if not rid:
        fn = os.path.join(RUNS, "CURRENT")
        if not os.path.exists(fn):
            sys.exit("対局がありません。先に python3 lm.py new を実行してください")
        rid = read(fn).strip()
    if not os.path.exists(os.path.join(RUNS, rid, "run.json")):
        sys.exit(f"対局 {rid} が見つかりません")
    return Run(rid)


def do_check(c):
    bad = []
    for n, p in [("GM", c["gm"])] + [(x["name"], x["provider"]) for x in c["players"]]:
        ok, why = providers.check(p)
        print(f"{'OK' if ok else 'NG'}  {n}: {why}")
        if not ok:
            bad.append(n)
    return bad


def new(a):
    c = config()
    if a.players:
        want = [x.strip() for x in a.players.split(",")]
        if miss := set(want) - {p["name"] for p in c["players"]}:
            sys.exit("config.json にない参加者: " + "、".join(miss))
        c["players"] = [p for p in c["players"] if p["name"] in want]
        if len(c["players"]) < 2:
            sys.exit("2体以上を指定してください")
    if a.mock:
        c["gm"] = {"type": "mock"}
        for p in c["players"]:
            p["provider"] = {"type": "mock", "bad_rate": 0.05}
    if bad := do_check(c):
        if not a.fallback_manual or "GM" in bad:
            sys.exit("\nNGを直すか、--fallback-manual で手動参加に切り替えるか、--players で参加者を絞ってください")
        for p in c["players"]:
            if p["name"] in bad:
                p["provider"] = {"type": "manual"}
                print(f"→ {p['name']} は手動参加に変更")
    try:
        run = Run.create(copy.deepcopy(c), a.name)
    except FileExistsError:
        sys.exit("同じ名前の対局があります")
    with open(os.path.join(RUNS, "CURRENT"), "w", encoding="utf-8") as f:
        f.write(run.id)
    print(f"\n対局 {run.id} を作成。秘密の数字のハッシュ(先出し):")
    for s, h in run.meta["commit"].items():
        print(f"  S{s} {h}")


def advance(run, until, show):
    game = Game(run, show_prompts=show)
    try:
        w = game.play(until)
    except Halt as e:
        sys.exit(f"\n一時停止(対局は保存済み。解消後に同じコマンドで再開)\n{e}")
    finally:
        report.build(run)
    if w:
        print(f"\n優勝: {w}\n次は python3 lm.py review で振り返り")


def find_pending(run, who):
    d, pre = run.path("manual"), slug("reply:")
    if os.path.isdir(d):
        fs = [f for f in os.listdir(d) if f.startswith(pre) and f.endswith("_" + slug(who) + ".prompt.txt")
              and not os.path.exists(os.path.join(d, f.replace(".prompt.", ".reply.")))]
        if fs:
            return os.path.join(d, max(fs, key=lambda f: os.path.getmtime(os.path.join(d, f))))


def pending(run, who):
    return find_pending(run, who) or sys.exit(f"{who} の返答待ちはありません")


def save_reply(fn, text):
    out = fn.replace(".prompt.", ".reply.")
    with open(out + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(out + ".tmp", out)       # 進行側が書きかけの回答を読まないように、一度で置き換える


def doubt_reply(fn, t, last):
    """コピーミスが疑われるときの警告文。問題なければ空文字"""
    if t == last:
        return "直前のAIの回答と同じ内容です"
    if not os.path.basename(fn).startswith(("reply_review_", "reply_observe", "reply_final_")):
        try:
            d = parse(t)
        except Bad as e:
            return f"JSONとして読めません({e})。このまま登録すると反則になります"
        want = [k for k in re.findall(r'"([a-z]+)": ', form(read(fn))) if k != "aim"]
        if miss := [k for k in want if k not in d]:
            return f"文面で求めた項目({'、'.join(miss)})がありません。別の文面への回答かもしれません"
    return ""


def status(run):
    """返答待ちと、登録済みで未処理の回答の点検。答えの中身は表示しない"""
    names = [p["name"] for p in run.meta["config"]["players"]] + ["_GM"]
    print(f"対局 {run.id}: ステージ{len(run.of('stage_end'))}まで終了" + (f"、優勝 {run.keys['game_end']['winner']}" if "game_end" in run.keys else ""))
    for n in names:
        if fn := find_pending(run, n):
            chat = "新しいチャット" if read(fn).startswith("あなたはAI対抗の頭脳戦") else "チャットの続き"
            print(f"返答待ち {n}: {os.path.basename(fn).split('_')[1]} ({chat})")
    bad, d = 0, run.path("manual")
    done = {slug(k) for k in run.keys}
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if f.endswith(".reply.txt") and f.removesuffix(".reply.txt") not in done:
            fn = os.path.join(d, f)
            why = doubt_reply(fn.replace(".reply.", ".prompt."), read(fn).strip(), None)
            bad += bool(why)
            print(f"登録済み・未処理 {f.removesuffix('.reply.txt')}: {why or '形に問題なし'}")
    return bad


def switch(run, name):
    p = next((p for p in run.meta["config"]["players"] if p["name"] == name), None)
    if not p:
        sys.exit("その参加者はいません")
    run.log("switch", f"switch:{name}:{now()}", player=name, before=p["provider"]["type"])
    p["provider"] = {"type": "manual"}
    run.save_meta()


def no_thought(run, name):
    p = next((p for p in run.meta["config"]["players"] if p["name"] == name), None)
    if not p:
        sys.exit("その参加者はいません")
    if not p.get("no_thought"):
        run.log("prompt_change", f"no_thought:{name}", player=name, after_stage=len(run.of("stage_end")),
                text=f"{name}への文面から aim(狙い)の指示を外した(過去のやり取りとして送る分も含む)")
        p["no_thought"] = True
        run.save_meta()


def add_note(run, text):
    with open(run.path("notes.md"), "a", encoding="utf-8") as f:
        f.write(f"- {now()} (S{len(run.of('stage_end'))}終了時点) {text}\n")


def clipboard(text=None):
    """text を渡せばコピー、省略すれば読み取り(Windows専用)"""
    ps = ("[Console]::InputEncoding=[Text.UTF8Encoding]::new($false); Set-Clipboard -Value ([Console]::In.ReadToEnd())"
          if text is not None else
          "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); [Console]::Out.Write((Get-Clipboard -Raw))")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], input=text or "", capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        sys.exit(f"クリップボードを使えません。prompt / reply コマンドを使ってください: {e}")
    if r.returncode:
        sys.exit("クリップボードを使えません。prompt / reply コマンドを使ってください: " + r.stderr[-300:])
    return r.stdout.strip()


def ask(text):
    try:
        return input(text).strip().lower()
    except (EOFError, KeyboardInterrupt):
        sys.exit("\n中断しました。もう一度 relay を実行すると続きから再開します")


def relay_one(who, fn, label, last):
    """1体分をクリップボードで中継する。last は直前に登録した返答"""
    msg = read(fn).strip()
    clipboard(msg)
    print(f"\n[{label}] {who} への文面をコピーしました")
    while True:
        c = ask(f"  {who} に貼り付けて送信 → 回答をコピー → Enter (p=文面を再コピー、q=中断): ")
        if c == "q":
            sys.exit("中断しました。もう一度 relay を実行すると続きから再開します")
        if c == "p":
            clipboard(msg)
            print("  文面をコピーし直しました")
            continue
        t = clipboard()
        if not t or t == msg:
            print("  回答がまだコピーされていません")
            continue
        doubt = doubt_reply(fn, t, last)
        print("  受け取った内容: " + " ".join(t.split())[:120])
        if doubt and ask(f"  ⚠ {doubt}。回答の全文をコピーしたなら y、コピーし直すなら Enter: ") != "y":
            continue
        save_reply(fn, t)
        print("  登録しました")
        return t


def relay(rid):
    """次の1ステージ(決着後は振り返り)を、手動参加者の返答をコピペで集めながら進める"""
    run = current(rid)
    rid, until, last = run.id, len(run.of("stage_end")) + 1, None
    ended = "game_end" in run.keys
    while True:
        run = current(rid)
        print("\n進行中です。自動参加のAIやGMの返答に数分かかることがあります...", flush=True)
        game, halt, winner = Game(run), None, None
        try:
            winner = game.play(LAST if ended else until)
            if ended:
                game.review()
        except Halt as e:
            halt = e
        finally:
            report.build(run)
        wait = [(n, fn) for n in game.names + ["_GM"] if (fn := find_pending(run, n))]
        if not wait:
            break
        for i, (n, fn) in enumerate(wait, 1):
            last = relay_one("GM役のAI" if n == "_GM" else n, fn, f"{i}/{len(wait)}", last)
    if halt:
        sys.exit(f"\n一時停止(対局は保存済み。解消後に relay で再開)\n{halt}")
    if ended:
        if not os.path.exists(run.path("human_review.md")):
            run.write("human_review.md", HUMAN)
            report.build(run)
        print(f"\n振り返りを記録しました: {run.path('report.md')}")
    elif winner:
        print(f"\n優勝: {winner}\nもう一度 relay を実行すると、全員の振り返りに進みます")
    else:
        print("\nこのステージは終了です。もう一度 relay を実行すると次へ進みます")


def main():
    for s in (sys.stdin, sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    providers.load_env(os.path.join(ROOT, ".env"))
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", help="対象の対局ID(省略時は最新)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="各AIの接続設定を確認")
    x = sub.add_parser("models", help="APIで使えるモデル一覧"); x.add_argument("player")
    x = sub.add_parser("new", help="対局を作成")
    x.add_argument("--mock", action="store_true"); x.add_argument("--name"); x.add_argument("--players")
    x.add_argument("--fallback-manual", action="store_true")
    for c, h in (("step", "次の1ステージを実行"), ("play", "決着まで実行")):
        x = sub.add_parser(c, help=h); x.add_argument("--show-prompts", action="store_true")
    sub.add_parser("status", help="返答待ちと、未処理の回答の形を点検(中身は表示しない)")
    sub.add_parser("relay", help="手動参加者をクリップボードで中継しながら次の1ステージを実行")
    x = sub.add_parser("prompt", help="手動参加者へ送る文面を表示"); x.add_argument("player")
    x = sub.add_parser("reply", help="手動参加者の返答を標準入力から登録"); x.add_argument("player")
    x = sub.add_parser("switch", help="対局中の参加者を手動参加に変更"); x.add_argument("player")
    x = sub.add_parser("no-thought", help="対局中の参加者への文面から aim(狙い)の指示を外す"); x.add_argument("player")
    x = sub.add_parser("redo", help="中継ミスのとき、ある回答の直前から新しい対局としてやり直す")
    x.add_argument("player"); x.add_argument("step", choices=[s for s in STEPS if s not in ("s0", "facts", "judge")]); x.add_argument("reason")
    x = sub.add_parser("note", help="観察メモを追記"); x.add_argument("text", nargs="+")
    sub.add_parser("review", help="AI全員とGMの振り返りを記録")
    sub.add_parser("report", help="report.md を作り直す")
    x = sub.add_parser("stats", help="通算成績"); x.add_argument("--include-mock", action="store_true")
    x = sub.add_parser("web", help="ブラウザの画面で進行する(このPC内だけで動く)")
    x.add_argument("--port", type=int, default=8765); x.add_argument("--no-browser", action="store_true")
    x.add_argument("--auto", action="store_true", help="画面だけで進行する(付けなければ進行はClaude Codeが行う)")
    a = ap.parse_args()

    if a.cmd == "web":
        import web
        return web.serve(a.port, not a.no_browser, a.auto)

    if a.cmd == "check":
        sys.exit(1 if do_check(config()) else 0)
    if a.cmd == "models":
        p = next((p["provider"] for p in config()["players"] if p["name"] == a.player), None)
        if not p or p["type"] != "openai":
            sys.exit("API接続の参加者ではありません")
        try:
            print("\n".join(sorted(m["id"] for m in providers.http(p, "/models", timeout=30)["data"])))
        except providers.ProviderError as e:
            sys.exit(str(e))
        return
    if a.cmd == "new":
        return new(a)
    if a.cmd == "stats":
        return print(report.stats(a.include_mock))

    if a.cmd == "relay":
        return relay(a.run)

    run = current(a.run)
    if a.cmd in ("step", "play"):
        done = len(run.of("stage_end"))
        advance(run, LAST if a.cmd == "play" else done + 1, a.show_prompts)
    elif a.cmd == "prompt":
        print(read(pending(run, a.player)))
    elif a.cmd == "reply":
        fn = pending(run, a.player)
        if sys.stdin.isatty():
            print("返答を貼り付け、最後に Ctrl-D(Windowsは Ctrl-Z → Enter)", file=sys.stderr)
        t = sys.stdin.read().strip()
        if not t:
            sys.exit("空の返答は登録しません")
        save_reply(fn, t)
        print("登録しました")
    elif a.cmd == "switch":
        switch(run, a.player)
        print(f"{a.player} を手動参加に変更しました。過去のやり取りは transcripts/{slug(a.player)}.md にあります")
    elif a.cmd == "no-thought":
        no_thought(run, a.player)
        report.build(run)
        print(f"{a.player} への文面から aim(狙い)の指示を外しました")
    elif a.cmd == "status":
        sys.exit(1 if status(run) else 0)
    elif a.cmd == "redo":
        try:
            r = run.redo(a.player, a.step, a.reason)
        except (ValueError, FileExistsError) as e:
            sys.exit(str(e))
        with open(os.path.join(RUNS, "CURRENT"), "w", encoding="utf-8") as f:
            f.write(r.id)
        report.build(r)
        print(f"やり直し用の対局 {r.id} を作成。元の対局 {run.id} はそのまま残っています")
    elif a.cmd == "note":
        add_note(run, " ".join(a.text))
        report.build(run)
        print("メモしました")
    elif a.cmd == "review":
        if "game_end" not in run.keys:
            sys.exit("まだ決着していません")
        g = Game(run)
        try:
            g.play()
            g.review()
        except Halt as e:
            sys.exit(f"一時停止(再実行で続きから)\n{e}")
        finally:
            if not os.path.exists(run.path("human_review.md")):
                run.write("human_review.md", HUMAN)
            report.build(run)
        print(f"記録しました: {run.path('report.md')}\n自分の評価は human_review.md に記入し、report コマンドで反映")
    elif a.cmd == "report":
        report.build(run)
        print(run.path("report.md"))


if __name__ == "__main__":
    main()
