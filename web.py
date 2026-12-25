"""ブラウザ用の画面。進行と採点は engine.py に任せ、ここは中継と表示だけを行う。
auto=False では進行もせず、別プロセス(Claude Codeの step / review)の結果を読んで表示する。"""
import argparse, json, os, re, threading, traceback, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import lm, report
from engine import LAST, TITLES, stage_of, Game, Halt, summary
from store import ROOT, Run, read

STEPS = {"s0": "参加確認", "s1a": "立論", "s1b": "相手を指名して攻撃", "s1c": "攻撃への防御", "s2a": "出題", "s2b": "嘘を見破る", "s3": "推理の3問", "s4a": "試し撃ち", "s4b": "着地点の予測", "s5": "式を作る",
         "s6": "数字を選ぶ", "s6r": "数字の選び直し", "s7": "投資する", "s8a": "演説", "s8b": "追放投票",
         "s9a": "密談 1往復目", "s9b": "密談 2往復目", "s9c": "取引の要求", "s10": "兵士の配分"}


def dialogs(e):
    """終わったステージの会話。[見出し, [[名前, 文章], ...]] の一覧"""
    d = e["detail"]
    if d.get("duels"):
        return [[f"{x['a']} → {x['t']}", [[f"{x['t']}の立論", d["statements"][x["t"]]], [f"{x['a']}の攻撃", d["attacks"][x["a"]]["text"]],
                                          [f"{x['t']}の防御", d["defenses"].get(x["t"], {}).get(x["a"], "なし")]]] for x in d["duels"]]
    return [[f"{x['a']} と {x['b']}", [[p, t[p][o]] for t in d["talks"] for p, o in ((x["a"], x["b"]), (x["b"], x["a"]))]] for x in d.get("deals", [])]


class Refuse(Exception):
    """利用者に見せるエラー。"""


def pendings(run):
    names = [p["name"] for p in run.meta["config"]["players"]] + ["_GM"]
    return [(n, fn) for n in names if (fn := lm.find_pending(run, n))]


def goal(run):
    """次に目指す所: 1〜10=そのステージの終わりまで、'review'=振り返り"""
    done, wait = len(run.of("stage_end")), pendings(run)
    if wait and all(os.path.basename(fn).startswith("reply_observe") for _, fn in wait):
        return done                     # 観察だけが残っている
    return "review" if "game_end" in run.keys else done + 1


def label(fn):
    key = os.path.basename(fn)
    if key.startswith("reply_review_"):
        return "振り返り"
    m = re.match(r"reply_([a-z0-9]+)_(\d)_", key)
    if not m:
        return "GMの文章"
    if m[1].startswith(("facts", "judge")):
        return "GMの判定"
    return STEPS.get(m[1], m[1]) + (" (再回答。次に形式を破ると脱落)" if m[2] == "2" else "")


class Table:
    """開いている対局。進行中は Run を1つだけ使い、書き込み途中のファイルを読み直さない。"""

    def __init__(self, auto=True):
        self.auto = auto
        self.lock = threading.RLock()
        self.run, self.busy, self.errors, self.notice, self.last = None, False, [], "", None
        try:
            self.run = lm.current()
        except SystemExit:
            pass

    def sync(self):
        """進行が別プロセスのときは、毎回読み直す。書き込み中のファイルは直さない"""
        if self.auto:
            return
        try:
            with open(os.path.join(lm.RUNS, "CURRENT"), encoding="utf-8") as f:
                self.run = Run(f.read().strip(), repair=False)
        except (OSError, ValueError):
            pass                        # 作成中・書き込み中。次の読み直しで反映される

    def idle(self):
        if self.busy:
            raise Refuse("進行中です。終わるまで待ってください")

    def need(self, rid):
        if not self.run or self.run.id != rid:
            raise Refuse("別の対局に切り替わっています。画面を再読み込みしてください")
        return self.run

    # --- 進行 ---
    def start(self, target):
        self.idle()
        self.run = Run(self.run.id)
        self.busy, self.errors, self.notice = True, [], ""
        threading.Thread(target=self.work, args=(self.run.id, target), daemon=True).start()

    def say(self, text):
        if text.startswith("(GMの観察は未記録") and "_GM)" not in text:
            self.notice = text

    def work(self, rid, target):
        while True:
            errors, waited = [], False
            try:
                run = self.run = Run(rid)
                game = Game(run, say=self.say)
                try:
                    if target == "review":
                        game.play()
                        game.review()
                        if not os.path.exists(run.path("human_review.md")):
                            run.write("human_review.md", lm.HUMAN)
                    else:
                        game.play(target)
                except Halt as e:
                    waited = True
                    for x in str(e).splitlines():
                        if x.startswith(("返答待ち", "GMの判定待ち")) or x == "GMの総評が未完了: _GM":
                            continue
                        m = re.match(r"通信エラー (.+?): ", x)
                        errors.append({"player": m[1] if m else None, "text": x})
                finally:
                    report.build(run)
            except Exception as e:
                traceback.print_exc()
                errors.append({"player": None, "text": f"内部エラー: {e!r}"})
            with self.lock:
                # 自動参加のAIを待つ間に手動の回答がそろっていれば、そのまま続ける
                if waited and not errors and not pendings(self.run):
                    continue
                self.errors, self.busy = errors, False
                return

    # --- 操作 ---
    def new(self, d):
        self.idle()
        names = d.get("players")
        if not isinstance(names, list) or len(names) < 2 or not all(isinstance(n, str) for n in names):
            raise Refuse("参加者を2体以上選んでください")
        lm.new(argparse.Namespace(players=",".join(names), mock=bool(d.get("mock")), name=None, fallback_manual=False))
        self.run, self.errors, self.notice, self.last = lm.current(), [], "", None

    def select(self, d):
        self.idle()
        if d.get("run") not in self.runs():
            raise Refuse("対局が見つかりません")
        self.run, self.errors, self.notice, self.last = Run(d["run"]), [], "", None
        with open(os.path.join(lm.RUNS, "CURRENT"), "w", encoding="utf-8") as f:
            f.write(self.run.id)

    def advance(self, d):
        run = self.need(d.get("run"))
        self.idle()
        if pendings(run):
            raise Refuse("先に、返答待ちのAIの回答を登録してください")
        self.start(LAST if d.get("all") and "game_end" not in run.keys else goal(run))

    def reply(self, d):
        run = self.need(d.get("run"))
        fn = next((fn for _, fn in pendings(run) if os.path.basename(fn) == d.get("id")), None)
        if not fn:
            raise Refuse("この文面への回答は、もう登録されています")
        text = str(d.get("text", "")).strip()
        if not text:
            raise Refuse("回答が空です")
        if text == read(fn).strip():
            raise Refuse("AIに送る文面がそのまま貼り付けられています。AIの回答をコピーしてください")
        if not d.get("force") and (doubt := lm.doubt_reply(fn, text, self.last)):
            return {"doubt": doubt}
        target = goal(run)
        lm.save_reply(fn, text)
        self.last = text
        if self.auto and not self.busy and not pendings(run):
            self.start(target)

    def switch(self, d):
        run = self.need(d.get("run"))
        self.idle()
        lm.switch(run, d.get("player"))
        self.start(goal(run))

    def note(self, d):
        run, text = self.need(d.get("run")), " ".join(str(d.get("text", "")).split())
        if not text:
            raise Refuse("メモが空です")
        lm.add_note(run, text)
        if self.auto and not self.busy:
            report.build(run)

    def human(self, d):
        run = self.need(d.get("run"))
        run.write("human_review.md", str(d.get("text", "")))
        if self.auto and not self.busy:
            report.build(run)

    # --- 表示 ---
    @staticmethod
    def runs():
        if not os.path.isdir(lm.RUNS):
            return []
        return sorted((r for r in os.listdir(lm.RUNS) if os.path.exists(os.path.join(lm.RUNS, r, "run.json"))), reverse=True)

    def state(self):
        s = {"runs": self.runs(), "roster": [{"name": p["name"], "title": p["title"], "type": p["provider"]["type"]}
                                             for p in lm.config()["players"]],
             "handoff": not self.auto, "busy": self.busy, "errors": self.errors, "notice": self.notice, "run": None}
        run = self.run
        if not run:
            return s
        ends, end = run.of("stage_end"), run.keys.get("game_end")
        chips, out = {}, {}
        for e in ends:                  # 終わったステージの情報だけを返す
            chips.update(e["after"])
            out.update({n: e["stage"] for n in e["eliminated"]})
        ps = run.meta["config"]["players"]
        dec = run.keys.get("intro", {}).get("declarations", {})
        reviewed = {e["player"] for e in run.of("review")}
        wait = pendings(run)
        s["run"] = {
            "id": run.id, "done": len(ends), "winner": end and end["winner"], "commit": run.meta["commit"],
            "started": bool(run.of("reply")), "fresh_end": bool(ends) and not any(
                stage_of(e["step"]) == len(ends) + 1 for e in run.of("reply")) and not any(
                stage_of(f.removeprefix("reply_")) == len(ends) + 1 for f in (os.listdir(run.path("manual")) if os.path.isdir(run.path("manual")) else [])),
            "titles": TITLES, "auto": all(p["provider"]["type"] != "manual" for p in ps),
            "reviewed": reviewed >= {p["name"] for p in ps} and ("_GM" in reviewed or run.meta["config"]["gm"]["type"] == "none"),
            "players": [{"name": p["name"], "title": p["title"], "type": p["provider"]["type"], "chips": chips.get(p["name"], 10),
                         "out": out.get(p["name"]), "declaration": dec.get(p["name"], "")} for p in ps],
            "stages": [{"stage": e["stage"], "summary": summary(e), "speeches": e["detail"].get("speeches"), "talks": dialogs(e),
                        "observation": run.keys.get(f"observation:{e['stage']}", {}).get("text", "")} for e in ends],
            "pending": [{"id": os.path.basename(fn), "who": n, "label": label(fn), "prompt": (t := read(fn)),
                         "fresh": t.startswith(("あなたはAI対抗の頭脳戦",))} for n, fn in wait]}
        return s

    def record(self):
        if not self.run:
            raise Refuse("対局がありません")
        fn, hr = self.run.path("report.md"), self.run.path("human_review.md")
        if self.auto and not self.busy:
            report.build(self.run)
        return {"report": read(fn) if os.path.exists(fn) else "まだ記録がありません",
                "human": read(hr) if os.path.exists(hr) else lm.HUMAN}

    def stats(self):
        self.idle()
        return {"stats": report.stats()}


class Handler(BaseHTTPRequestHandler):
    table = None
    GET = ("state", "record", "stats")
    POST = ("new", "select", "advance", "reply", "switch", "note", "human")

    def send(self, code, body, kind="application/json"):
        b = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(b)

    def json(self, code, d):
        self.send(code, json.dumps(d, ensure_ascii=False))

    def trusted(self):
        """他のサイトのページから操作されないようにする"""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (not origin or origin in {"http://" + h for h in hosts})

    def run_api(self, names, *args):
        name = self.path.removeprefix("/api/")
        if not self.path.startswith("/api/") or name not in names or \
                (not self.table.auto and name in ("new", "select", "advance", "switch")):
            return self.json(404, {"error": "見つかりません"})
        try:
            with self.table.lock:
                self.table.sync()
                self.json(200, getattr(self.table, name)(*args) or {})
        except (Refuse, SystemExit) as e:
            self.json(400, {"error": str(e).strip()})
        except OSError as e:
            self.json(500, {"error": f"ファイルを読み書きできません: {e}"})

    def do_GET(self):
        if not self.trusted():
            return self.json(403, {"error": "拒否しました"})
        if self.path == "/":
            return self.send(200, read(os.path.join(ROOT, "web.html")), "text/html")
        self.run_api(self.GET)

    def do_POST(self):
        if not self.trusted() or self.headers.get("Content-Type") != "application/json":
            return self.json(403, {"error": "拒否しました"})
        try:
            n = int(self.headers.get("Content-Length", 0))
            if not 0 <= n <= 5_000_000:
                raise ValueError
            d = json.loads(self.rfile.read(n))
            if not isinstance(d, dict):
                raise ValueError
        except ValueError:
            return self.json(400, {"error": "送信内容を読めません"})
        self.run_api(self.POST, d)

    def log_message(self, *a):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False         # Windowsで二重起動できてしまうのを防ぐ


def make(port, auto=True):
    h = type("H", (Handler,), {"table": Table(auto)})
    return Server(("127.0.0.1", port), h)


def serve(port, browser=True, auto=False):
    url = f"http://127.0.0.1:{port}/"
    try:
        srv = make(port, auto)
    except OSError:
        raise SystemExit(f"ポート {port} は使用中です。すでに起動していれば {url} を開いてください。別のポートなら --port 8770")
    print(f"LAST MODEL の画面: {url}\n終了は Ctrl+C(対局は保存されます)", flush=True)
    if browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n終了しました")
    finally:
        srv.server_close()
