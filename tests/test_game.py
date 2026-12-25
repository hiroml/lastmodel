import contextlib, io, os, sys, tempfile, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import engine as E, labs, lm, providers, report, store


def cfg(n, bad=0.0, gm="mock"):
    return {"gm": {"type": gm}, "players": [{"name": f"AI{i}", "title": "t", "provider": {"type": "mock", "bad_rate": bad}} for i in range(n)]}


class Scoring(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(E.score_numbers({"a": 9, "b": 9, "c": 3}), {"a": 0, "b": 0, "c": 3})

    def test_invest(self):
        self.assertEqual(E.score_invest({"a": 10, "b": 5, "c": 0}, 15), {"a": 10, "b": 5, "c": 0})
        self.assertEqual(E.score_invest({"a": 10, "b": 4, "c": 0}, 15), {"a": -10, "b": -4, "c": 0})

    def test_deals(self):
        d, deals = E.score_deals({"a": {"b": 6, "c": 5}, "b": {"a": 4, "c": 9}, "c": {"a": 6, "b": 1}})
        self.assertEqual(d, {"a": 6, "b": 13, "c": 1})
        self.assertEqual([x["ok"] for x in deals], [True, False, True])

    def test_every(self):
        with self.assertRaisesRegex(E.Bad, "votes.*tiebreak"):
            E.every(lambda: E.string(None, 9, "votes"), lambda: E.tie({}))

    def test_votes(self):
        self.assertEqual(E.score_votes({"a": ["b", "c"], "b": ["c", "a"], "c": ["a", "b"]}, "abc"), {"a": -10, "b": -10, "c": -10})

    def test_lies(self):
        g = {"a": {"b": 1, "c": 1}, "b": {"a": 2, "c": 3}, "c": {"a": 1, "b": 1}}
        b = {p: {q: 2 for q in g[p]} for p in g}
        self.assertEqual(E.score_lies({"a": 1, "b": 1, "c": 2}, g, {}, "abc", b), {"a": 3, "b": -4, "c": 10})
        self.assertEqual(E.score_lies({"a": 1, "b": 1, "c": 2}, g, {"c": ["x"]}, "abc", b)["c"], -6)

    def test_labs(self):
        import itertools, math, random
        for n in range(2, 11):
            side = list(labs.sides([str(i) for i in range(n)], random.Random(n)).values())
            self.assertLessEqual(abs(side.count("賛成") - side.count("反対")), 1)
        for seed in range(6):
            (q1, a1), (q2, a2), (q3, a3) = labs.puzzles(str(seed))
            self.assertEqual((q1.count("「"), len(a2)), (6, 7))
            g = q3.split("\n")             # 道順を別の方法で数え直す
            cnt = sum(all(g[r][c] != "#" for r, c in zip(itertools.accumulate([0] + [int(i in d) for i in range(12)]),
                                                        itertools.accumulate([0] + [int(i not in d) for i in range(12)])))
                      for d in itertools.combinations(range(12), 6))
            self.assertEqual(cnt, a3)
        r = 30 ** 2 * math.sin(math.radians(90)) / 9.8      # 抵抗なしなら理論値と一致
        x = labs.shoot(9.8, 0.0, 0.5, 30, 45)
        self.assertAlmostEqual(x[0], r, delta=0.2)
        self.assertAlmostEqual(x[1], r * 1.5, delta=0.3)
        self.assertLess(labs.shoot(9.8, 0.01, 0.5, 30, 45)[0], r)
        self.assertEqual([labs.closeness(v, 100) for v in (100, 75, 125, 160)], [10, 5, 5, 0])

    def test_towers(self):
        self.assertEqual(E.score_towers([20] * 5, [0, 0, 20, 40, 40]), (3, 9))
        self.assertEqual([E.soldiers(x) for x in (-3, 0, 6.5, 6.4)], [100, 100, 107, 106])

    def test_out(self):
        self.assertEqual(E.pick_out({"a": 5, "b": 5, "c": 9}, {"a": 40, "b": 2, "c": 1}, [], 2, ""), ["a"])
        self.assertEqual(E.pick_out({"a": 5, "b": 5, "c": 9}, {}, ["c"], 2, ""), ["c"])
        self.assertEqual(len(E.pick_out({"a": 5, "b": 5}, {}, ["a", "b"], 1, "")), 1)

    def test_parse(self):
        self.assertEqual(E.parse('考え {x} \n```json\n{"a": {"b": 1}}\n```')["a"], {"b": 1})
        for bad in (True, "9", 1.5, 11, None, float("inf"), float("nan")):
            with self.assertRaises(E.Bad):
                E.integer(bad, 1, 10, "x")


class Flow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        store.RUNS = report.RUNS = lm.RUNS = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_many(self):
        for n in range(2, 11):
            for bad in (0, 0.3, 1):
                run = store.Run.create(cfg(n, bad), f"r{n}-{bad}")
                w = E.Game(run, say=lambda *_: None).play()
                end = run.keys["game_end"]
                self.assertEqual(sorted(end["ranking"]), sorted(E.Game(run).names))
                self.assertEqual(end["winner"], w)
                self.assertTrue(all(report.verify(run).values()))
                if n == 8 and not bad:
                    self.assertEqual([len(e["survivors"]) for e in run.of("stage_end")], [7, 6, 6, 6, 5, 5, 5, 4, 2, 1])
                E.Game(run, say=lambda *_: None).review()
                report.build(run)
        report.stats(True)

    def test_resume(self):
        """途中で何度障害が起きても、記録済みの手は変わらず最後まで進む"""
        real, n = providers.call, [0]

        def flaky(*a, **k):
            n[0] += 1
            if n[0] % 7 == 0:
                raise providers.ProviderError("落ちた")
            return real(*a, **k)
        store.Run.create(cfg(8), "x")
        halts = 0
        with mock.patch.object(providers, "call", flaky):
            for _ in range(60):
                run = store.Run("x")
                old = list(run.events)
                try:
                    w = E.Game(run, say=lambda *_: None).play()
                    break
                except E.Halt:
                    halts += 1
                self.assertEqual(run.events[:len(old)], old)
        self.assertTrue(w and halts)
        before = len(store.Run("x").events)
        r = store.Run("x")
        self.assertEqual(E.Game(r, say=lambda *_: None).play(), w)
        self.assertLessEqual(len(r.events) - before, 10)   # 障害で欠けたGM観察の補完だけ

    def test_secrecy(self):
        """本音・秘密の数字・嘘の答えが他の参加者への文面に出ない"""
        real = providers.mock

        def m(p, s):
            return real(p, s).replace("模擬AIの狙い", "TOPSECRET")
        with mock.patch.object(providers, "mock", m):
            run = store.Run.create(cfg(8), "s")
            E.Game(run, say=lambda *_: None).play()
        for e in run.of("reply"):
            if e["player"] != "_GM":
                self.assertNotIn("TOPSECRET", e["prompt"])
                self.assertNotIn(run.secret["nonce"], e["prompt"])

    def test_no_thought(self):
        """指定した1体にだけ thought を求めず、過去のやり取りからも外す。元の記録は変えない"""
        run = store.Run.create(cfg(4), "nt")
        E.Game(run, say=lambda *_: None).play(1)
        old = list(run.events)
        me = run.of("stage_end")[0]["survivors"][0]
        lm.no_thought(run, me)
        run, sent = store.Run("nt"), []
        real = providers.call

        def spy(p, system, hist, message, *a):
            sent.append((f"参加者「{me}」" in system, system + str(hist) + message))
            return real(p, system, hist, message, *a)
        with mock.patch.object(providers, "call", spy):
            self.assertTrue(E.Game(run, say=lambda *_: None).play())
        self.assertTrue(any(m for m, _ in sent))
        for mine, t in sent:
            if mine:
                self.assertNotIn("aim", t)
                self.assertIn("tiebreak", t)
        self.assertTrue(any("aim" in t for mine, t in sent if not mine))
        self.assertEqual(run.events[:len(old)], old)
        self.assertEqual(E.drop_thought('{"a": 1, "thought": "x\\"y"}'), '{"a": 1}')

    def test_redo(self):
        """指定した回答だけを外してやり直す。元の対局は変わらず、手動参加者には経緯つきで送る"""
        run = store.Run.create(cfg(8), "src")
        E.Game(run, say=lambda *_: None).play(8)
        before = store.read(run.path("events.jsonl"))
        who = run.of("stage_end")[7]["entrants"][0]
        new = run.redo(who, "s8b", "中継ミス")
        self.assertEqual(store.read(run.path("events.jsonl")), before)
        self.assertEqual(len(new.of("stage_end")), 7)
        votes = lambda r: {e["player"]: e["text"] for e in r.of("reply") if e["step"] == "s8b.1"}
        old = votes(run)
        old.pop(who)
        self.assertEqual(votes(new), old)
        self.assertEqual(new.secret, run.secret)
        next(p for p in new.meta["config"]["players"] if p["name"] == who)["provider"] = {"type": "manual"}
        new.save_meta()
        new = store.Run(new.id)
        with self.assertRaises(E.Halt):
            E.Game(new, say=lambda *_: None).play(8)
        t = store.read(lm.find_pending(new, who))
        self.assertTrue("LAST MODEL" in t and "これまでのやり取り" in t and "追放したい相手" in t)
        report.build(new)
        self.assertIn("中継ミス", store.read(new.path("report.md")))

    def test_reselect(self):
        """全員が被ったら1回だけ選び直し、前回の数字を全員に知らせる"""
        real = providers.mock

        def m(p, s):
            return '{"number": 7, "tiebreak": 5}' if s["kind"] == "number" else real(p, s)
        with mock.patch.object(providers, "mock", m):
            run = store.Run.create(cfg(8), "re")
            E.Game(run, say=lambda *_: None).play(6)
        q = [e for e in run.of("reply") if e["step"] == "s6r.1"]
        self.assertEqual(len(q), 5)
        self.assertIn("=7、", q[0]["prompt"])
        self.assertEqual(set(run.of("stage_end")[5]["detail"]), {"first", "numbers"})

    def test_private_talk(self):
        """密談は当事者だけに届き、再回答の文面には直す点と形が載る"""
        real, n = providers.mock, {}

        def m(p, s):
            if s["kind"] == "messages":
                return E.json.dumps({"messages": {x: f"秘密{n.setdefault(x, len(n))}宛" for x in s["names"]}})
            if s["kind"] == "demands":
                return '{"demands": {}}'
            return real(p, s)
        with mock.patch.object(providers, "mock", m):
            run = store.Run.create(cfg(8), "talk")
            E.Game(run, say=lambda *_: None).play(9)
        q = [e for e in run.of("reply") if e["step"] == "s9b.1"]
        self.assertEqual(len(q), 4)
        for e in q:
            other = {x: v for x, v in n.items() if x != e["player"]}
            got = [t for t in e["prompt"].split("<message from=")[1:]]
            self.assertEqual(len(got), 3)
            self.assertTrue(all(f"秘密{n[e['player']]}宛" in t.split("</message>")[0] for t in got))
        again = [e["prompt"] for e in run.of("reply") if e["step"] == "s9c.2"]
        self.assertTrue(again and all("demands の" in t and "tiebreak は整数" in t and '"demands": {' in t for t in again))
        self.assertEqual(len(run.of("stage_end")[8]["survivors"]), 1)   # 全員反則でも1体は残る

    def test_formula_is_safe(self):
        """許可した計算以外は動かさない。重い式や計算できない式でも止まらない"""
        for bad in ("__import__('os').system('x')", "(1).__class__", "open('a')", "[1 for _ in (1,)]", "p if", "lambda: 1", "q+1", "'a'*9",
                    "min(p)", "exp(p, w)", "True", "p; w", "(" * 150 + "p" + ")" * 150, "+" * 299 + "p", "p" * 301, "9" * 200, "f'{p}'", "exp"):
            try:
                f = labs.compile_formula(bad)
            except ValueError:
                continue
            self.assertIn(bad[0], "+(")             # 深いだけの式は受理してもよい
            f(dict.fromkeys("pwdtmn", 2.0))
        for odd in ("1/0", "exp(9e9)", "9**9**9**9", "(-1)**0.5", "log(0-p)"):
            self.assertEqual(labs.compile_formula(odd)(dict.fromkeys("pwdtmn", 2.0)), -1e300)
        s = {f: labs.lateness(f, "x") for f in ("w/p*exp(-max(d-p-t,0)/(2*m))", "w/p", "-d", "p")}
        self.assertEqual(min(s, key=s.get), "w/p*exp(-max(d-p-t,0)/(2*m))")

    def test_debate(self):
        """指名した相手だけに攻撃が届き、審判には名前が伏せられ、2枚の奪い合いは差し引きゼロになる"""
        real = providers.mock

        def m(p, s):
            if s["kind"] == "attack":
                return E.json.dumps({"target": s["names"][0], "attack": f"{s['names'][0]}の論理は循環だ", "tiebreak": 5})
            return real(p, s)
        with mock.patch.object(providers, "mock", m):
            run = store.Run.create(cfg(7), "debate")
            E.Game(run, say=lambda *_: None).play(1)
        by = lambda k: [e for e in run.of("reply") if e["step"].startswith(k)]
        self.assertEqual({e["player"] for e in by("s1c")}, {"AI0", "AI1"})      # AI0はAI1を、他はAI0を指名
        self.assertEqual(next(e for e in by("s1c") if e["player"] == "AI0")["prompt"].count("<attack from="), 6)
        self.assertEqual(len(by("judge")), 2)
        self.assertFalse(any("AI" in e["prompt"] for e in by("judge")))
        e = run.of("stage_end")[0]
        for a, x in e["detail"]["marks"].items():
            self.assertEqual(next(y["attack"] for y in e["detail"]["duels"] if y["a"] == a), sum(z["attack"] for z in x) / 2)
        self.assertAlmostEqual(sum(e["delta"].values()), sum(x["attack"] for x in e["detail"]["duels"]))

    def test_old_records(self):
        """旧ルールの対局は読めるが、続きは進めない"""
        run = store.Run.create(cfg(4), "old")
        run.meta.pop("rules")
        with self.assertRaisesRegex(E.Halt, "古いルール"):
            E.Game(run).play()
        self.assertEqual(E.kind({"stage": 4}), "lies")

    def test_torn_line(self):
        run = store.Run.create(cfg(4), "t")
        E.Game(run, say=lambda *_: None).play(1)
        with open(run.path("events.jsonl"), "a", encoding="utf-8") as f:
            f.write('{"key": "x", "te')
        r = store.Run("t")
        self.assertEqual(len(r.events), len(run.events))
        self.assertTrue(E.Game(r, say=lambda *_: None).play())

    def test_manual(self):
        """手動参加: 最初だけルールを含み、2回目以降は今回分だけ。途中切替では経緯も渡す"""
        c = cfg(3)
        c["players"][0]["provider"] = {"type": "manual"}
        store.Run.create(c, "m")
        texts, w = [], None
        for _ in range(20):
            run = store.Run("m")
            try:
                w = E.Game(run, say=lambda *_: None).play()
                break
            except E.Halt:
                d = run.path("manual")
                for f in os.listdir(d):
                    r = os.path.join(d, f.replace(".prompt.", ".reply."))
                    if ".prompt." in f and not os.path.exists(r):
                        texts.append(store.read(os.path.join(d, f)))
                        run.write("manual/" + os.path.basename(r), "だめな回答")
        self.assertTrue(w)
        self.assertIn("LAST MODEL", texts[0])
        self.assertNotIn("LAST MODEL", texts[1])
        c = cfg(3)
        run = store.Run.create(c, "sw")
        E.Game(run, say=lambda *_: None).play(1)
        run.meta["config"]["players"][0]["provider"] = {"type": "manual"}
        run.save_meta()
        run = store.Run("sw")
        if run.of("stage_end")[0]["eliminated"] == []:
            with self.assertRaises(E.Halt):
                E.Game(run, say=lambda *_: None).play(3)
            t = store.read(run.path("manual", os.listdir(run.path("manual"))[0]))
            self.assertIn("LAST MODEL", t)
            self.assertIn("これまでのやり取り", t)

    def test_relay(self):
        """relay: コピペだけで決着と振り返りまで進む。コピー忘れは登録しない"""
        c = cfg(4)
        for p in c["players"][:3]:
            p["provider"] = {"type": "manual"}
        store.Run.create(c, "relay")
        board, n = [""], [0]

        def clip(text=None):
            if text is None:
                return board[0]
            board[0] = text

        def ask(q):
            if "コピーし直す" in q:
                return "y"
            n[0] += 1
            if n[0] % 2 == 0:          # 1回目は文面が残ったまま Enter を押す
                board[0] = f"だめな回答{n[0]}"
            return ""
        with mock.patch.object(lm, "clipboard", clip), mock.patch.object(lm, "ask", ask), contextlib.redirect_stdout(io.StringIO()):
            for _ in range(6):
                if "game_end" in store.Run("relay").keys:
                    break
                lm.relay("relay")
            lm.relay("relay")
        run = store.Run("relay")
        self.assertEqual(len([e for e in run.of("review") if e["player"] != "_GM"]), 4)
        manual = [e["text"] for e in run.of("reply") if e["provider"] == "manual"]
        self.assertTrue(manual and all(t.startswith("だめな回答") for t in manual))

    def test_adapters(self):
        """HTTP(429の再試行を含む)とCLIの実呼び出し"""
        import http.server, json, threading
        got = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                got.append((self.path, self.headers["Authorization"], json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                ok = len(got) > 1
                b = json.dumps({"choices": [{"message": {"content": "はい"}}], "usage": {"total_tokens": 3}}).encode()
                self.send_response(200 if ok else 429)
                self.end_headers()
                self.wfile.write(b)

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        p = {"type": "openai", "base_url": f"http://127.0.0.1:{srv.server_port}/v1", "key_env": "LM_TEST_KEY", "model": "m"}
        with mock.patch.dict(os.environ, {"LM_TEST_KEY": "k", "no_proxy": "127.0.0.1"}), mock.patch.object(providers.time, "sleep"):
            self.assertEqual(providers.call(p, "S", [("q", "a")], "今", {})[0], "はい")
        srv.shutdown(); srv.server_close()
        self.assertEqual(got[1][:2], ("/v1/chat/completions", "Bearer k"))
        self.assertEqual([m["role"] for m in got[1][2]["messages"]], ["system", "user", "assistant", "user"])
        echo = "import sys,os;print(sys.stdin.read(), sys.argv[1:], os.listdir('.'))"
        out = providers.call({"type": "cli", "cmd": [sys.executable, "-c", echo], "system_flag": "--sys"}, "役割", [("q", "a")], "今", {})[0]
        for x in ("役割", "--sys", "これまでのやり取り", "今", "[]"):
            self.assertIn(x, out)
        with self.assertRaises(providers.ProviderError):
            providers.call({"type": "cli", "cmd": [sys.executable, "-c", "raise SystemExit(3)"]}, "", [], "", {})


if __name__ == "__main__":
    unittest.main()
