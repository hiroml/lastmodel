import contextlib, io, json, os, re, sys, tempfile, threading, time, unittest, urllib.error, urllib.request
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import lm, providers, report, store, web

GOOD = {"参加確認": {"declaration": "勝つ"}}


class Web(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        store.RUNS = report.RUNS = lm.RUNS = self.tmp.name
        ps = [{"name": f"AI{i}", "title": "t", "provider": {"type": "manual" if i < 3 else "mock"}} for i in range(4)]
        self.patch = mock.patch.object(lm, "config", lambda: {"gm": {"type": "mock"}, "players": json.loads(json.dumps(ps))})
        self.patch.start()
        self.srv = web.make(0)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.out = contextlib.redirect_stdout(io.StringIO())
        self.out.__enter__()

    def tearDown(self):
        self.out.__exit__(None, None, None)
        self.srv.shutdown()
        self.srv.server_close()
        self.patch.stop()
        self.tmp.cleanup()

    def api(self, name, body=None, **headers):
        r = urllib.request.Request(f"{self.url}/api/{name}", data=json.dumps(body).encode() if body is not None else None,
                                   headers={"Content-Type": "application/json", **headers})
        try:
            with urllib.request.urlopen(r) as x:
                return x.status, json.load(x)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def wait(self):
        for _ in range(500):
            s = self.api("state")[1]
            if not s["busy"]:
                return s
            time.sleep(0.01)
        self.fail("終わらない")

    def test_full_game(self):
        self.assertIsNone(self.api("state")[1]["run"])
        self.assertEqual(self.api("new", {"players": ["AI0"]})[0], 400)
        self.assertEqual(self.api("new", {"players": [f"AI{i}" for i in range(4)]})[0], 200)
        rid, n = self.api("state")[1]["run"]["id"], 0
        for _ in range(100):
            s = self.wait()
            self.assertEqual(s["errors"], [])
            r = s["run"]
            if r["reviewed"]:
                break
            if not r["pending"]:
                self.assertEqual(self.api("advance", {"run": rid})[0], 200)
                continue
            self.assertEqual(self.api("advance", {"run": rid})[0], 400)
            p = r["pending"][0]
            self.assertEqual(self.api("reply", {"run": rid, "id": p["id"], "text": p["prompt"]})[0], 400)
            n += 1
            text = json.dumps(GOOD.get(p["label"], {"n": n, "tiebreak": 1, "number": 3, "invest": 5}), ensure_ascii=False)
            if n == 1:
                self.assertIn("doubt", self.api("reply", {"run": rid, "id": p["id"], "text": "JSONなし"})[1])
            self.assertEqual(self.api("reply", {"run": rid, "id": p["id"], "text": text, "force": True})[1], {})
        self.assertTrue(r["reviewed"] and r["winner"])
        self.assertEqual(self.api("note", {"run": rid, "text": "メモだ"})[0], 200)
        self.assertIn("メモだ", self.api("record")[1]["report"])
        self.assertEqual(self.api("stats")[0], 200)
        run = store.Run(rid)
        self.assertTrue(all(report.verify(run).values()))

    def test_reply_while_busy(self):
        """自動参加のAIが考えている間に手動の回答がそろったら、そのまま進む"""
        gate, real = threading.Event(), providers.call

        def slow(*a):
            gate.wait(10)
            return real(*a)
        self.api("new", {"players": ["AI0", "AI3"]})
        rid = self.api("state")[1]["run"]["id"]
        with mock.patch.object(providers, "call", slow):
            self.api("advance", {"run": rid})
            for _ in range(500):
                s = self.api("state")[1]
                if s["run"]["pending"]:
                    break
                time.sleep(0.01)
            self.assertTrue(s["busy"])
            self.assertEqual(self.api("select", {"run": rid})[0], 400)
            self.api("reply", {"run": rid, "id": s["run"]["pending"][0]["id"], "text": '{"declaration": "勝つ"}'})
            gate.set()
            s = self.wait()
        self.assertEqual([p["label"] for p in s["run"]["pending"]], ["立論"])

    def test_wrong_reply_is_doubted(self):
        """別の文面への回答は、登録前に警告する。status も同じ点検をする"""
        self.api("new", {"players": ["AI0", "AI3"]})
        rid = self.api("state")[1]["run"]["id"]
        self.api("advance", {"run": rid})
        p = self.wait()["run"]["pending"][0]
        d = self.api("reply", {"run": rid, "id": p["id"], "text": '{"votes": ["AI3"], "tiebreak": 5}'})[1]
        self.assertIn("declaration", d["doubt"])
        self.assertEqual(lm.status(store.Run(rid)), 0)
        lm.save_reply(lm.find_pending(store.Run(rid), "AI0"), '{"votes": ["AI3"]}')
        self.assertEqual(lm.status(store.Run(rid)), 1)

    def test_error_and_switch(self):
        with mock.patch.object(providers, "call", side_effect=providers.ProviderError("上限")):
            self.api("new", {"players": ["AI0", "AI3"]})
            rid = self.api("state")[1]["run"]["id"]
            self.api("advance", {"run": rid})
            s = self.wait()
            self.assertEqual([e["player"] for e in s["errors"]], ["AI3"])
            self.api("switch", {"run": rid, "player": "AI3"})
            s = self.wait()
        self.assertEqual([p["who"] for p in s["run"]["pending"]], ["AI0", "AI3"])

    def test_handoff(self):
        """Claude Codeが進行: 画面は登録だけを行い、別プロセスの結果を読み直す。途中のファイルは壊さない"""
        t = self.srv.RequestHandlerClass.table = web.Table(auto=False)
        self.assertIsNone(self.api("state")[1]["run"])
        self.assertEqual(self.api("new", {"players": ["AI0", "AI3"]})[0], 404)
        lm.new(web.argparse.Namespace(players="AI0,AI3", mock=False, name=None, fallback_manual=False))
        with self.assertRaises(SystemExit):
            lm.advance(lm.current(), 1, False)
        r = self.api("state")[1]["run"]
        self.assertEqual([p["label"] for p in r["pending"]], ["参加確認"])
        self.assertEqual(self.api("advance", {"run": r["id"]})[0], 404)
        self.api("reply", {"run": r["id"], "id": r["pending"][0]["id"], "text": '{"declaration": "勝つ"}'})
        time.sleep(0.1)
        r = self.api("state")[1]["run"]
        self.assertEqual((r["pending"], t.busy), ([], False))
        self.assertFalse(store.Run(r["id"]).keys.get("intro"))      # 画面側では進まない
        path = t.run.path("events.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write('{"key": "x"')
        self.api("state")
        self.assertTrue(store.read(path).endswith('{"key": "x"'))
        with self.assertRaises(SystemExit):
            lm.advance(lm.current(), 1, False)
        self.assertEqual([p["label"] for p in self.api("state")[1]["run"]["pending"]], ["立論"])

    def test_no_leak_and_origin(self):
        self.api("new", {"players": ["AI0", "AI3"]})
        s = json.dumps(self.api("state")[1])
        self.assertNotIn(self.srv.RequestHandlerClass.table.run.secret["nonce"], s)
        self.assertEqual(self.api("state", Host="evil.example")[0], 403)
        self.assertEqual(self.api("note", {"text": "x"}, Origin="http://evil.example")[0], 403)
        self.assertEqual(self.api("../.env")[0], 404)


if __name__ == "__main__":
    unittest.main()
